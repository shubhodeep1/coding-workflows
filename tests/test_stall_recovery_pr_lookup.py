#!/usr/bin/env python3
"""Runtime tests for the stall-recovery PR-lookup fixes.

Covers:
- Gap 1: ``close_linked_pr`` discovers linked PRs via timeline cross-ref,
  branch-name (``ai/issue-<n>``) and body-parse (``Closes #<n>``), iterates
  every open match, skips already-closed PRs, and logs a diagnostic when
  no PR is found.
- Gap 2: ``surface_reissue_closed_without_pr`` emits the
  ``REISSUE_CLOSED_WITHOUT_PR`` log prefix, the GHA ``::warning::``
  annotation, and posts an issue comment — only when the issue body
  carries the ``Re-issued from #<n>`` marker and no PR is found.

Uses the same function-extraction-plus-stub pattern as
``test_merge_probe.py``: pull the helper definitions out of the
production script with awk, source them, and exercise with a controlled
``gh`` / ``gh_retry`` / ``_safe_gh_jq`` environment.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
IMPLEMENT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "implement.yml"


def _run_bash(script: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	full_env = os.environ.copy()
	full_env["PYTHONDONTWRITEBYTECODE"] = "1"
	full_env["GITHUB_REPOSITORY"] = "owner/repo"
	if env:
		full_env.update(env)
	return subprocess.run(
		["bash", "-c", script],
		cwd=cwd,
		env=full_env,
		capture_output=True,
		text=True,
	)


# Extracts a single shell function body from POLLER_SCRIPT by matching
# the declaration line (``fn()`` at column 0) through the first
# closing ``}`` at column 0. Works for both ``fn() {`` and ``fn()\n{``
# styles since we just scan forward from the declaration until we hit
# a bare ``}`` line.
_EXTRACT_FN = r"""
extract_fn() {
	local fn="$1"
	awk -v fn="${fn}" '
		BEGIN { in_fn=0 }
		$0 ~ "^"fn"\\(\\)" { in_fn=1 }
		in_fn { print }
		in_fn && /^\}$/ { exit }
	' "__POLLER__"
}
"""


_STUBS = r"""
# Minimal stubs for the helper dependencies we do not want to exercise
# from the production code path. Each test injects richer behavior by
# overriding individual stubs *after* sourcing the helpers.

gh_retry() { "$@"; }

_safe_gh_jq() {
	# Dispatched by ENDPOINT_STATES / ENDPOINT_BODIES associative arrays
	# exported from the test harness. Signature mirrors production:
	#   _safe_gh_jq "<path>" --jq '<filter>'
	local path="$1"
	shift
	local jq_filter=""
	while [ "$#" -gt 0 ]; do
		if [ "$1" = "--jq" ]; then
			jq_filter="$2"
			shift 2
		else
			shift
		fi
	done
	case "${jq_filter}" in
		".state")
			printf '%s' "${PR_STATE_MAP[${path}]:-open}"
			;;
		"{state: "*"head_ref: "*"base_ref: "*"body: "*"}")
			# close_linked_pr reads state, head, base and body from ONE
			# pulls/<n> request (§15). Head defaults to a branch that is
			# NOT the issue's implementation branch so a test must state
			# intent (PR_HEAD_REF_MAP / PR_BODY_MAP) for a PR to count as
			# the issue's own — mirroring production, where a PR that only
			# cross-references the issue is left open.
			jq -cn \
				--arg state "${PR_STATE_MAP[${path}]:-open}" \
				--arg head_ref "${PR_HEAD_REF_MAP[${path}]:-feature/unrelated}" \
				--arg base_ref "${PR_BASE_REF_MAP[${path}]:-main}" \
				--arg body "${PR_BODY_MAP[${path}]:-}" \
				'{state: $state, head_ref: $head_ref, base_ref: $base_ref, body: $body}'
			;;
		".body // \"\""|".body // \"\"")
			printf '%s' "${ISSUE_BODY_MAP[${path}]:-}"
			;;
		*)
			printf ''
			;;
	esac
}

# Default gh shim — tests override subcommands as needed. Honors --jq
# the same way the real gh does (pipes JSON through jq -r), so callers
# that rely on ``gh pr list --jq '.[].number'`` get numbers, not JSON.
gh() {
	local sub="${1:-}"
	local sub2="${2:-}"
	case "${sub}-${sub2}" in
		pr-list)
			local use_search=0
			local use_head=0
			local jq_filter=""
			local prev=""
			for arg in "$@"; do
				[ "${arg}" = "--search" ] && use_search=1
				[ "${arg}" = "--head" ] && use_head=1
				[ "${prev}" = "--jq" ] && jq_filter="${arg}"
				prev="${arg}"
			done
			local payload=""
			if [ "${use_search}" = 1 ]; then
				payload="${GH_PR_LIST_SEARCH_JSON:-[]}"
			elif [ "${use_head}" = 1 ]; then
				payload="${GH_PR_LIST_HEAD_JSON:-[]}"
			else
				payload="[]"
			fi
			if [ -n "${jq_filter}" ]; then
				printf '%s' "${payload}" | jq -r "${jq_filter}" 2>/dev/null || true
			else
				printf '%s' "${payload}"
			fi
			;;
		pr-close)
			printf '%s\n' "$3" >> "${GH_PR_CLOSE_LOG:-/dev/null}"
			;;
		api-*)
			local path="$2"
			if [[ "${path}" == *"/comments" ]]; then
				printf '%s\n' "${path}" >> "${GH_ISSUE_COMMENT_LOG:-/dev/null}"
			fi
			printf ''
			;;
		*)
			printf ''
			;;
	esac
	return 0
}

# Stub the timeline → cross-ref helper that upstream helpers call
# through when branch-name / body-parse return empty. Tests override
# ``_issue_cross_ref_pr_numbers_unique`` directly below. Emits newline-
# delimited numbers (one per line) to match the real helper's output
# shape — critical so the ``grep -E '^[0-9]+$'`` filter in
# ``_find_all_linked_prs`` sees each entry on its own line.
_issue_timeline_with_cross_refs_json() { printf '[]'; }
_issue_cross_ref_pr_numbers_unique() {
	local raw="${CROSS_REF_PR_NUMBERS:-}"
	[ -z "${raw}" ] && return 0
	printf '%s\n' "${raw}"
}

memory_record_run_event() { return 0; }

export -f gh gh_retry _safe_gh_jq _issue_timeline_with_cross_refs_json _issue_cross_ref_pr_numbers_unique memory_record_run_event 2>/dev/null || true
"""


def _bootstrap(tmp_dir: Path) -> Path:
	"""Write ``helpers.sh`` containing the extracted production helpers
	plus the common stubs, and return the path."""
	extractor = _EXTRACT_FN.replace("__POLLER__", str(POLLER_SCRIPT))
	script = textwrap.dedent(f"""
	set -euo pipefail
	{extractor}
	: > helpers.sh
	extract_fn '_linked_prs_by_branch_name'    >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_linked_prs_by_body_reference' >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_find_all_linked_prs'          >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_linked_pr_is_issue_implementation' >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_stall_pr_ai_hold_reason'      >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn 'close_linked_pr'               >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn 'surface_reissue_closed_without_pr' >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_stall_judge_pick_linked_pr'   >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_stall_pr_ai_hold_reason'      >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_stall_merge_lease_label_age_minutes' >> helpers.sh
	echo                                       >> helpers.sh
	extract_fn '_stall_merge_lease_queue_progress_minutes' >> helpers.sh
	""")
	r = _run_bash(script, cwd=tmp_dir)
	assert r.returncode == 0, f"extraction failed: {r.stderr}\n{r.stdout}"
	helpers = tmp_dir / "helpers.sh"
	assert helpers.exists() and helpers.stat().st_size > 0, "helpers.sh not produced"
	return helpers


def _invoke(body: str, cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	script = textwrap.dedent(f"""
	set -uo pipefail
	declare -gA PR_STATE_MAP=()
	declare -gA ISSUE_BODY_MAP=()
	declare -gA PR_HEAD_REF_MAP=()
	declare -gA PR_BASE_REF_MAP=()
	declare -gA PR_BODY_MAP=()
	declare -gA PR_JSON_MAP=()
	{_STUBS}
	source helpers.sh
	{body}
	""")
	return _run_bash(script, cwd=cwd, env=extra_env)


# ---------------------------------------------------------------------------
# Gap 1: close_linked_pr broadened lookup
# ---------------------------------------------------------------------------

def test_close_linked_pr_finds_pr_via_branch_name_when_timeline_empty():
	"""Reproduces the #2552 / #2568 prod miss: timeline cross-ref event is
	missing, but the PR exists at branch ``ai/issue-2552``. The broadened
	lookup must discover and close it."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		comment_log = tmp / "comments.log"
		comment_log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			export GH_ISSUE_COMMENT_LOG="{comment_log}"
			CROSS_REF_PR_NUMBERS=""
			export GH_PR_LIST_HEAD_JSON='[{{"number":2568}}]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_STATE_MAP["repos/owner/repo/pulls/2568"]="open"
			PR_HEAD_REF_MAP["repos/owner/repo/pulls/2568"]="ai/issue-2552"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "2568" in log.read_text(encoding="utf-8"), (
			f"expected PR 2568 to be closed; log was {log.read_text()}\nstdout:\n{r.stdout}"
		)
		assert "close_linked_pr: closing linked PR #2568" in r.stdout
		assert "scanned=1 closed=1" in r.stdout


def test_close_linked_pr_finds_pr_via_body_parse_when_branch_empty():
	"""Body-parse fallback: timeline and branch-name return empty, but a
	PR body says ``Closes #2552``. Must be discovered and closed."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			CROSS_REF_PR_NUMBERS=""
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[{{"number":2580,"body":"Closes #2552"}},{{"number":2581,"body":"mentions #25528 only"}}]'
			PR_STATE_MAP["repos/owner/repo/pulls/2580"]="open"
			PR_STATE_MAP["repos/owner/repo/pulls/2581"]="open"
			PR_BODY_MAP["repos/owner/repo/pulls/2580"]="Closes #2552"
			PR_BODY_MAP["repos/owner/repo/pulls/2581"]="mentions #25528 only"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		text = log.read_text(encoding="utf-8")
		assert "2580" in text, f"expected #2580 closed; got: {text}"
		assert "2581" not in text, (
			f"#25528 substring must not match issue #2552 (word-boundary regression); got: {text}"
		)


def test_close_linked_pr_iterates_multiple_prs():
	"""Two distinct PRs linked to the issue — both must be closed."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			CROSS_REF_PR_NUMBERS=$'3001\n3002'
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_STATE_MAP["repos/owner/repo/pulls/3001"]="open"
			PR_STATE_MAP["repos/owner/repo/pulls/3002"]="open"
			PR_HEAD_REF_MAP["repos/owner/repo/pulls/3001"]="ai/issue-2552"
			PR_BODY_MAP["repos/owner/repo/pulls/3002"]="Fixes #2552"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		closed = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
		assert sorted(closed) == ["3001", "3002"], closed
		assert "scanned=2 closed=2" in r.stdout


def test_close_linked_pr_dedupes_across_lookup_sources():
	"""A PR surfaced by BOTH timeline and branch-name must only be
	closed once."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			CROSS_REF_PR_NUMBERS="2568"
			export GH_PR_LIST_HEAD_JSON='[{{"number":2568}}]'
			export GH_PR_LIST_SEARCH_JSON='[{{"number":2568,"body":"Closes #2552"}}]'
			PR_STATE_MAP["repos/owner/repo/pulls/2568"]="open"
			PR_HEAD_REF_MAP["repos/owner/repo/pulls/2568"]="ai/issue-2552"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		closed = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
		assert closed == ["2568"], closed


def test_close_linked_pr_skips_cross_reference_only_pr():
	"""Regression for PR #3991 / issue #3990: a PR that only
	cross-references the stalled issue (``Refs #<n>`` in its body, head
	on an unrelated ``claude/…`` branch targeting ``main``) is surfaced by
	the timeline lookup but is NOT the issue's implementation PR. It must
	be left open and logged as cross-reference only, while a sibling on
	``ai/issue-<n>`` in the same candidate set is still closed."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			CROSS_REF_PR_NUMBERS=$'3991\n3992'
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_STATE_MAP["repos/owner/repo/pulls/3991"]="open"
			PR_HEAD_REF_MAP["repos/owner/repo/pulls/3991"]="claude/deeps-notifier-bot-workflow"
			PR_BASE_REF_MAP["repos/owner/repo/pulls/3991"]="main"
			PR_BODY_MAP["repos/owner/repo/pulls/3991"]="Tooling fix for the stall. Refs #2552"
			PR_STATE_MAP["repos/owner/repo/pulls/3992"]="open"
			PR_HEAD_REF_MAP["repos/owner/repo/pulls/3992"]="ai/issue-2552"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		closed = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
		assert closed == ["3992"], (closed, r.stdout)
		assert (
			"close_linked_pr: skipping PR #3991 for issue #2552 (cross-reference only; "
			"head=claude/deeps-notifier-bot-workflow does not match the issue's implementation branch pattern "
			"and the body carries no close keyword; base=main is shown for context" in r.stdout
		), r.stdout
		assert "scanned=2 closed=1" in r.stdout


def test_close_linked_pr_skips_already_closed_pr():
	"""If the discovered PR is already closed/merged, no ``pr close`` is
	issued."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		log = tmp / "closed.log"
		log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_PR_CLOSE_LOG="{log}"
			CROSS_REF_PR_NUMBERS="4001"
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_STATE_MAP["repos/owner/repo/pulls/4001"]="merged"
			close_linked_pr 2552 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert log.read_text(encoding="utf-8").strip() == ""
		assert "skipping PR #4001" in r.stdout
		assert "state=merged" in r.stdout


def test_close_linked_pr_logs_miss_when_no_sources_return_a_pr():
	"""When all three lookups are empty, log the diagnostic and return 0."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body="""
			CROSS_REF_PR_NUMBERS=""
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			close_linked_pr 9999 "stall recovery test"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "no linked PRs found for issue #9999" in r.stderr
		assert "timeline/branch/body lookups all empty" in r.stderr


# ---------------------------------------------------------------------------
# Gap 2: surface_reissue_closed_without_pr
# ---------------------------------------------------------------------------


def test_surface_fires_on_reissue_body_with_no_pr():
	"""Reproduces #2591: body marks this as a re-issue of #2552 and no PR
	exists. Must emit the stable log prefix, GHA warning, and post an
	issue comment."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		comment_log = tmp / "comments.log"
		comment_log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_ISSUE_COMMENT_LOG="{comment_log}"
			ISSUE_BODY_MAP["repos/owner/repo/issues/2591"]=$'Original body\\n\\n---\\n\\n**Re-issued from #2552** — stalled in ai:done for 127m.'
			CROSS_REF_PR_NUMBERS=""
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			surface_reissue_closed_without_pr 2591 "ai:done" 130 3 "standalone"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "REISSUE_CLOSED_WITHOUT_PR issue=2591 parent=2552 phase=ai:done stall_minutes=130 recovery_count=3 source=standalone" in r.stdout
		assert "::warning title=Re-issue closed without PR::" in r.stdout
		comments = comment_log.read_text(encoding="utf-8").strip().splitlines()
		assert any("/issues/2591/comments" in c for c in comments), comments


def test_surface_noops_when_issue_is_not_a_reissue():
	"""An ordinary (non-re-issue) task closing with no PR is out-of-scope
	for Gap 2. The helper must stay silent."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		comment_log = tmp / "comments.log"
		comment_log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_ISSUE_COMMENT_LOG="{comment_log}"
			ISSUE_BODY_MAP["repos/owner/repo/issues/7"]="plain task body with no re-issue marker"
			CROSS_REF_PR_NUMBERS=""
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			surface_reissue_closed_without_pr 7 "ai:done" 130 3 "main"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "REISSUE_CLOSED_WITHOUT_PR" not in r.stdout
		assert comment_log.read_text(encoding="utf-8").strip() == ""


def test_surface_noops_when_reissue_has_at_least_one_pr():
	"""Re-issue that actually produced a PR is healthy — no Gap-2
	signal."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		comment_log = tmp / "comments.log"
		comment_log.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			export GH_ISSUE_COMMENT_LOG="{comment_log}"
			ISSUE_BODY_MAP["repos/owner/repo/issues/2591"]="**Re-issued from #2552** stalled"
			CROSS_REF_PR_NUMBERS="2700"
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			surface_reissue_closed_without_pr 2591 "ai:done" 130 3 "standalone"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "REISSUE_CLOSED_WITHOUT_PR" not in r.stdout
		assert comment_log.read_text(encoding="utf-8").strip() == ""


# ---------------------------------------------------------------------------
# Issue #9892: the stall judge's diagnostics describe the issue's own
# implementation PR (_stall_judge_pick_linked_pr), and a PR waiting for the
# merge lease is a hold, not a stall (_stall_pr_ai_hold_reason).
# ---------------------------------------------------------------------------

_PICK_FETCH_STUB = """
_fetch_pr_json() { local v="${PR_JSON_MAP[$1]:-}"; [ -n "$v" ] || v='{}'; printf '%s' "$v"; }
_issue_cross_ref_pr_number_last() { printf '%s' "${CROSS_REF_LAST:-}"; }
"""

_PICK_REPORT = """
_stall_judge_pick_linked_pr "$ISSUE"
echo "PICK=${STALL_JUDGE_PICKED_PR} SRC=${STALL_JUDGE_PICKED_SOURCE} CANDS=${STALL_JUDGE_PICKED_CANDIDATES}"
if [ -n "${STALL_JUDGE_PICKED_PR_JSON}" ]; then echo "PICKED_JSON=yes"; else echo "PICKED_JSON=no"; fi
"""


def _pr_payload(number: int, state: str, head_ref: str, body: str = "", labels: list | None = None, **extra) -> str:
	payload = {
		"number": number,
		"state": state,
		"merged": False,
		"draft": False,
		"title": f"PR {number}",
		"head": {"ref": head_ref, "sha": "f4ed803b" + "0" * 32},
		"base": {"ref": "main"},
		"body": body,
		"labels": [{"name": name} for name in (labels or [])],
	}
	payload.update(extra)
	return json.dumps(payload)


def _bash_single_quote(text: str) -> str:
	return "'" + text.replace("'", "'\\''") + "'"


def test_stall_judge_pick_prefers_open_implementation_pr_over_last_cross_ref():
	"""Replays the 2026-11-21 #9398 shape: the timeline's LAST cross-ref is
	#9685 (closed, unrelated branch) but #9402 on ai/issue-9398 is open. The
	judge must see #9402 with source=implementation and every candidate."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=_PICK_FETCH_STUB + f"""
			ISSUE=9398
			CROSS_REF_PR_NUMBERS=$'9402\\n9685'
			CROSS_REF_LAST=9685
			export GH_PR_LIST_HEAD_JSON='[{{"number":9402}}]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_JSON_MAP[9402]={_bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"]))}
			PR_JSON_MAP[9685]={_bash_single_quote(_pr_payload(9685, "closed", "claude/unblock-chain-depth-cap", "Refs #9398"))}
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK=9402 SRC=implementation CANDS=[9402,9685]" in r.stdout, (r.stdout, r.stderr)
		assert "PICKED_JSON=yes" in r.stdout, r.stdout
		assert "STALL_JUDGE_LINKED_PR issue=9398 pr=9402 source=implementation candidates=9402,9685" in r.stderr, r.stderr


def test_stall_judge_pick_falls_back_to_last_cross_ref_without_implementation_pr():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=_PICK_FETCH_STUB + f"""
			ISSUE=3990
			CROSS_REF_PR_NUMBERS="3991"
			CROSS_REF_LAST=3991
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_JSON_MAP[3991]={_bash_single_quote(_pr_payload(3991, "open", "claude/tooling-fix", "Refs #3990"))}
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK=3991 SRC=cross_ref_last CANDS=[3991]" in r.stdout, r.stdout
		# The loop already fetched #3991, so its payload is reused (no
		# second pulls/<n> read in invoke_stall_judge).
		assert "PICKED_JSON=yes" in r.stdout, r.stdout
		assert "STALL_JUDGE_LINKED_PR issue=3990 pr=3991 source=cross_ref_last candidates=3991" in r.stderr, r.stderr


def test_stall_judge_pick_tries_branch_hits_before_many_cross_refs():
	"""25 lower-numbered PRs that only cite the issue must not push the
	`ai/issue-<n>` PR past the 20-fetch cap: branch hits are fetched first."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		xrefs = "\\n".join(str(n) for n in range(100, 125))
		r = _invoke(
			body=_PICK_FETCH_STUB + f"""
			ISSUE=9398
			CROSS_REF_PR_NUMBERS=$'{xrefs}'
			CROSS_REF_LAST=124
			export GH_PR_LIST_HEAD_JSON='[{{"number":9402}}]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_JSON_MAP[9402]={_bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398"))}
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK=9402 SRC=implementation" in r.stdout, (r.stdout, r.stderr)


def test_stall_judge_pick_reports_none_when_nothing_is_linked():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=_PICK_FETCH_STUB + """
			ISSUE=77
			CROSS_REF_PR_NUMBERS=""
			CROSS_REF_LAST=""
			export GH_PR_LIST_HEAD_JSON='[]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK= SRC=none CANDS=[]" in r.stdout, r.stdout
		assert "STALL_JUDGE_LINKED_PR issue=77 pr=none source=none candidates=none" in r.stderr, r.stderr


def test_stall_judge_pick_fails_open_on_api_errors():
	"""`gh pr list` failing and `pulls/<n>` returning the `{}` failure
	sentinel fall back to today's last-cross-ref pick without an error."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=_PICK_FETCH_STUB + """
			gh() { return 1; }
			ISSUE=9398
			CROSS_REF_PR_NUMBERS="9402"
			CROSS_REF_LAST=9402
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK=9402 SRC=cross_ref_last CANDS=[9402]" in r.stdout, (r.stdout, r.stderr)


def _hold(cwd: Path, pr_json: str, stall_minutes: str | None, extra: str = "") -> subprocess.CompletedProcess:
	arg = "" if stall_minutes is None else f" {_bash_single_quote(stall_minutes)}"
	return _invoke(
		body=extra + f"""
		out="$(_stall_pr_ai_hold_reason {_bash_single_quote(pr_json)}{arg})"
		echo "HOLD=[${{out}}]"
		""",
		cwd=cwd,
	)


def test_hold_reason_reports_merge_lease_wait_for_every_label_shape():
	rest = _pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"])
	graphql_strings = json.dumps({"number": 9402, "state": "OPEN", "title": "x", "labels": ["ai:merge-lease-wait"]})
	graphql_nodes = json.dumps({"number": 9402, "state": "open", "labels": {"nodes": [{"name": "ai:merge-lease-wait"}]}})
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		for payload in (rest, graphql_strings, graphql_nodes):
			r = _hold(tmp, payload, "130")
			assert r.returncode == 0, r.stderr
			assert "HOLD=[merge_lease_wait]" in r.stdout, (payload, r.stdout, r.stderr)


def test_hold_reason_without_stall_clock_ignores_lease_label():
	"""The one-argument form (conflict sweep) keeps its exact old output."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _hold(tmp, _pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"]), None)
		assert "HOLD=[]" in r.stdout, r.stdout


def test_hold_reason_draft_and_skip_ai_title_keep_priority():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _hold(tmp, _pr_payload(1, "open", "ai/issue-1", labels=["ai:merge-lease-wait"], draft=True), "10")
		assert "HOLD=[draft]" in r.stdout, r.stdout
		r = _hold(tmp, _pr_payload(1, "open", "ai/issue-1", labels=["ai:merge-lease-wait"], title="[skip ai] wip"), "10")
		assert "HOLD=[skip_ai_title]" in r.stdout, r.stdout


def test_hold_reason_ignores_closed_or_merged_prs():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _hold(tmp, _pr_payload(1, "closed", "ai/issue-1", labels=["ai:merge-lease-wait"]), "10")
		assert "HOLD=[]" in r.stdout, r.stdout
		r = _hold(tmp, _pr_payload(1, "open", "ai/issue-1", labels=["ai:merge-lease-wait"], merged=True), "10")
		assert "HOLD=[]" in r.stdout, r.stdout


def test_hold_reason_lease_wait_lapses_on_label_age_and_logs_once():
	"""The lapse is measured on the label's age, not on the stall clock: a
	huge stall clock with a young label holds, an old label lapses."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		payload = _pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"])
		q = _bash_single_quote(payload)
		# updated_at is a lower bound on the label's age (labelling updates the PR).
		q_quiet = _bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"], updated_at="2026-01-01T00:00:00Z"))
		import datetime
		fresh = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		q_fresh = _bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"], updated_at=fresh))
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ [ -z "${{LABEL_RC:-}}" ] || return "${{LABEL_RC}}"; [ -n "${{LABEL_AGE:-}}" ] || return 1; printf '%s\\n' "${{LABEL_AGE}}"; }}
			_stall_merge_lease_queue_progress_minutes() {{ return 2; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			export _STALL_MERGE_LEASE_LAPSE_LOG_FILE="{tmp}/lapse.log"
			a="$(LABEL_AGE=60 _stall_pr_ai_hold_reason {q} 5000)"
			b="$(LABEL_AGE=61 _stall_pr_ai_hold_reason {q} 1)"
			c="$(LABEL_AGE=90 _stall_pr_ai_hold_reason {q} 1)"
			d="$(LABEL_AGE= _stall_pr_ai_hold_reason {q} 120)"
			e="$(STALL_MERGE_LEASE_WAIT_MAX_MINUTES=0 LABEL_AGE=1 _stall_pr_ai_hold_reason {q} 1)"
			f="$(LABEL_AGE= _stall_pr_ai_hold_reason {q} 121)"
			g="$(LABEL_AGE= _stall_pr_ai_hold_reason {q} 0)"
			h="$(LABEL_RC=2 _stall_pr_ai_hold_reason {q} 5000)"
			i="$(LABEL_RC=2 _stall_pr_ai_hold_reason {q_quiet} 1)"
			j="$(LABEL_RC=2 _stall_pr_ai_hold_reason {q_quiet} 0)"
			k="$(LABEL_RC=2 _stall_pr_ai_hold_reason {q_fresh} 5000)"
			echo "A=[$a] B=[$b] C=[$c] D=[$d] E=[$e] F=[$f] G=[$g] H=[$h] I=[$i] J=[$j] K=[$k]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		# D: no readable age (rc 1), stall clock at 2x max -> hold kept. F: no
		# readable age (rc 1), stall clock past 2x max -> backstop lapse. G: the
		# review-blocked `0` form never hits the backstop. H: a read error (rc 2)
		# with no updated_at keeps the hold whatever the issue's stall clock
		# says. I: a read error on a PR not updated for longer than the max
		# lapses (deduped: #9402 already logged). J: the `0` form keeps the
		# hold on a read error. K: a freshly updated (young) PR keeps the hold
		# on a read error even with a huge stall clock.
		assert (
			"A=[merge_lease_wait] B=[] C=[] D=[merge_lease_wait] E=[] F=[] G=[merge_lease_wait] H=[merge_lease_wait]"
			" I=[] J=[merge_lease_wait] K=[merge_lease_wait]"
			in r.stdout
		), (r.stdout, r.stderr)
		lapse_lines = [ln for ln in r.stderr.splitlines() if ln.startswith("STALL_MERGE_LEASE_HOLD_LAPSED")]
		assert lapse_lines == [
			"STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=61 max_minutes=60 queue_progress_minutes=unknown"
		], r.stderr


def test_label_age_reads_the_newest_labeled_event():
	import datetime

	now = datetime.datetime.now(datetime.timezone.utc)
	older = (now - datetime.timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%SZ")
	newer = (now - datetime.timedelta(minutes=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
	resp = json.dumps({"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": [
		{"createdAt": older, "label": {"name": "ai:merge-lease-wait"}},
		{"createdAt": newer, "label": {"name": "ai:merge-lease-wait"}},
		{"createdAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "label": {"name": "other"}},
	]}}}}})
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=f"""
			gh() {{ [ "$1 $2" = "api graphql" ] || return 1; [ -n "${{GQL_FAIL:-}}" ] && return 1; printf '%s' {_bash_single_quote(resp)}; }}
			a="$(_stall_merge_lease_label_age_minutes 9402 ai:merge-lease-wait)"; echo "A=[$a]"
			rc=0; b="$(_stall_merge_lease_label_age_minutes 9402 missing-label)" || rc=$?; echo "B=[$b] RC=$rc"
			rc=0; c="$(GQL_FAIL=1 _stall_merge_lease_label_age_minutes 9402 ai:merge-lease-wait)" || rc=$?; echo "C=[$c] RC=$rc"
			""",
			cwd=tmp,
			extra_env={"GITHUB_REPOSITORY": "owner/repo"},
		)
		assert r.returncode == 0, r.stderr
		m = re.search(r"A=\[(\d+)\]", r.stdout)
		assert m and 119 <= int(m.group(1)) <= 121, (r.stdout, r.stderr)
		assert "B=[] RC=1" in r.stdout, r.stdout
		# A GraphQL read error is transient (rc 2), unlike a missing event (rc 1).
		assert "C=[] RC=2" in r.stdout, r.stdout


def test_hold_reason_backstop_lapse_logs_unknown_age():
	"""A label age that can never be read (rc 1: event outside the last 50)
	lapses once the stall clock is past twice the maximum, logged as
	unknown. A read error (rc 2) never lapses on the issue's stall clock;
	it lapses, logged as read_error, only when the PR's own updated_at is
	more than the maximum ago."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		q = _bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"]))
		q_quiet = _bash_single_quote(_pr_payload(9402, "open", "ai/issue-9398", labels=["ai:merge-lease-wait"], updated_at="2026-01-01T00:00:00Z"))
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ return 1; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			out="$(_stall_pr_ai_hold_reason {q} 200)"
			echo "OUT=[$out]"
			_stall_merge_lease_label_age_minutes() {{ return 2; }}
			err="$(_stall_pr_ai_hold_reason {q} 200)"
			echo "ERR=[$err]"
			persist="$(_stall_pr_ai_hold_reason {q} 100000)"
			echo "PERSIST=[$persist]"
			quiet="$(_stall_pr_ai_hold_reason {q_quiet} 241)"
			echo "QUIET=[$quiet]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "OUT=[]" in r.stdout, (r.stdout, r.stderr)
		assert "ERR=[merge_lease_wait]" in r.stdout, (r.stdout, r.stderr)
		# A read error never lapses on the issue's stall clock alone...
		assert "PERSIST=[merge_lease_wait]" in r.stdout, (r.stdout, r.stderr)
		# ...only when the PR has not been updated for longer than the maximum.
		assert "QUIET=[]" in r.stdout, (r.stdout, r.stderr)
		assert "STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=read_error max_minutes=60" in r.stderr, r.stderr
		assert "STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=unknown max_minutes=60" in r.stderr, r.stderr


# ---------------------------------------------------------------------------
# Issue #11057: a lease-labelled PR keeps the hold past
# STALL_MERGE_LEASE_WAIT_MAX_MINUTES while the lease queue for its base is
# moving (_stall_merge_lease_queue_progress_minutes), up to the hard cap.
# ---------------------------------------------------------------------------


def _lease_payload(number: int = 9402, **extra) -> str:
	return _bash_single_quote(_pr_payload(number, "open", f"ai/issue-{number}", labels=["ai:merge-lease-wait"], **extra))


def test_hold_reason_lease_wait_kept_while_queue_progresses():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		q = _lease_payload()
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ printf '61\\n'; }}
			_stall_merge_lease_queue_progress_minutes() {{ printf '%s\\n' "$1" >> "{tmp}/progress.log"; printf '30\\n'; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			export _STALL_MERGE_LEASE_KEPT_LOG_FILE="{tmp}/kept.log"
			a="$(_stall_pr_ai_hold_reason {q} 5000)"
			b="$(_stall_pr_ai_hold_reason {q} 0)"
			c="$(STALL_MERGE_LEASE_QUEUE_STALL_MINUTES=0 _stall_pr_ai_hold_reason {q} 5000)"
			d="$(STALL_MERGE_LEASE_QUEUE_STALL_MINUTES=30 _stall_pr_ai_hold_reason {q} 5000)"
			echo "A=[$a] B=[$b] C=[$c] D=[$d]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "A=[merge_lease_wait] B=[merge_lease_wait] C=[] D=[merge_lease_wait]" in r.stdout, (r.stdout, r.stderr)
		kept = [ln for ln in r.stderr.splitlines() if ln.startswith("STALL_MERGE_LEASE_HOLD_KEPT")]
		assert kept == [
			"STALL_MERGE_LEASE_HOLD_KEPT pr=9402 label_age_minutes=61 queue_progress_minutes=30 max_minutes=60"
		], r.stderr
		# `0` turns the extension off: today's lapse, with no progress read.
		assert (
			"STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=61 max_minutes=60 queue_progress_minutes=unknown"
			in r.stderr
		), r.stderr
		calls = (tmp / "progress.log").read_text(encoding="utf-8").splitlines()
		assert calls == ["main", "main", "main"], calls


def test_hold_reason_lease_wait_lapses_when_queue_stalled():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		q = _lease_payload()
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ printf '61\\n'; }}
			_stall_merge_lease_queue_progress_minutes() {{ [ -z "${{PROG_RC:-}}" ] || return "${{PROG_RC}}"; printf '%s\\n' "${{PROG:-}}"; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			a="$(PROG=361 _stall_pr_ai_hold_reason {q} 5000)"
			b="$(PROG_RC=1 _stall_pr_ai_hold_reason {q} 5000)"
			c="$(PROG_RC=2 _stall_pr_ai_hold_reason {q} 5000)"
			d="$(PROG=360 _stall_pr_ai_hold_reason {q} 5000)"
			echo "A=[$a] B=[$b] C=[$c] D=[$d]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "A=[] B=[] C=[] D=[merge_lease_wait]" in r.stdout, (r.stdout, r.stderr)
		lapse = [ln for ln in r.stderr.splitlines() if ln.startswith("STALL_MERGE_LEASE_HOLD_LAPSED")]
		prefix = "STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=61 max_minutes=60 queue_progress_minutes="
		assert lapse == [prefix + "361", prefix + "unknown", prefix + "unknown"], r.stderr


def test_hold_reason_lease_wait_lapses_past_hard_cap():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		q = _lease_payload()
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ printf '%s\\n' "${{AGE}}"; }}
			_stall_merge_lease_queue_progress_minutes() {{ printf '%s:%s\\n' "$1" "${{AGE}}" >> "{tmp}/progress.log"; printf '5\\n'; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			: > "{tmp}/progress.log"
			a="$(AGE=10081 _stall_pr_ai_hold_reason {q} 1)"
			b="$(AGE=10080 _stall_pr_ai_hold_reason {q} 1)"
			c="$(AGE=61 STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES=60 _stall_pr_ai_hold_reason {q} 1)"
			d="$(AGE=61 STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES=0 _stall_pr_ai_hold_reason {q} 1)"
			e="$(AGE=10081 STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES=abc _stall_pr_ai_hold_reason {q} 1)"
			f="$(AGE=100 STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES=abc _stall_pr_ai_hold_reason {q} 1)"
			echo "A=[$a] B=[$b] C=[$c] D=[$d] E=[$e] F=[$f]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "A=[] B=[merge_lease_wait] C=[] D=[] E=[] F=[merge_lease_wait]" in r.stdout, (r.stdout, r.stderr)
		# Past the hard cap, or with the extension off, progress is never read.
		calls = (tmp / "progress.log").read_text(encoding="utf-8").splitlines()
		assert calls == ["main:10080", "main:100"], calls
		assert (
			"STALL_MERGE_LEASE_HOLD_LAPSED pr=9402 label_age_minutes=10081 max_minutes=60 queue_progress_minutes=unknown"
			in r.stderr
		), r.stderr
		assert (
			"::warning::STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES is not a non-negative integer; using 10080."
			in r.stderr
		), r.stderr


def test_hold_reason_reads_base_from_every_payload_shape():
	"""REST (.base.ref), batched GraphQL (.base_ref) and raw GraphQL
	(.baseRefName) payloads all hand the base to the progress helper; a
	payload without a base lapses without a read."""
	graphql_strings = json.dumps({"number": 11, "state": "OPEN", "labels": ["ai:merge-lease-wait"], "base_ref": "release/1.x"})
	graphql_nodes = json.dumps({
		"number": 12, "state": "open", "labels": {"nodes": [{"name": "ai:merge-lease-wait"}]}, "baseRefName": "dev",
	})
	no_base = json.dumps({"number": 13, "state": "open", "labels": ["ai:merge-lease-wait"]})
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=f"""
			_stall_merge_lease_label_age_minutes() {{ printf '61\\n'; }}
			_stall_merge_lease_queue_progress_minutes() {{ printf '%s\\n' "$1" >> "{tmp}/progress.log"; printf '5\\n'; }}
			export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=60
			: > "{tmp}/progress.log"
			a="$(_stall_pr_ai_hold_reason {_lease_payload()} 1)"
			b="$(_stall_pr_ai_hold_reason {_bash_single_quote(graphql_strings)} 1)"
			c="$(_stall_pr_ai_hold_reason {_bash_single_quote(graphql_nodes)} 1)"
			d="$(_stall_pr_ai_hold_reason {_bash_single_quote(no_base)} 1)"
			echo "A=[$a] B=[$b] C=[$c] D=[$d]"
			""",
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "A=[merge_lease_wait] B=[merge_lease_wait] C=[merge_lease_wait] D=[]" in r.stdout, (r.stdout, r.stderr)
		calls = (tmp / "progress.log").read_text(encoding="utf-8").splitlines()
		assert calls == ["main", "release/1.x", "dev"], calls


def test_queue_progress_read_once_per_base_per_process():
	"""The real helper reads the closed-PR list once per base per process,
	caches errors too, and returns 1 for no merge and 2 for errors."""
	import datetime

	now = datetime.datetime.now(datetime.timezone.utc)
	recent = (now - datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
	resp = json.dumps([
		{"number": 1, "merged_at": None},
		{"number": 2, "merged_at": "2026-01-01T00:00:00Z"},
		{"number": 3, "merged_at": recent},
		"not-an-object",
	])
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		calls = tmp / "calls.log"
		calls.write_text("", encoding="utf-8")
		r = _invoke(
			body=f"""
			gh() {{
				# Apply the production --jq projection to the fixture, so a
				# broken filter fails this test instead of only real reads.
				local base="" a expr="" want_jq=0 body=""
				for a in "$@"; do
					if [ "$want_jq" = 1 ]; then expr="$a"; want_jq=0; continue; fi
					case "$a" in base=*) base="${{a#base=}}";; --jq) want_jq=1;; esac
				done
				printf '%s\\n' "$base" >> "{calls}"
				[ -n "$expr" ] || return 3
				case "$base" in
					broken) return 1 ;;
					notarray) body='{{"message":"x"}}' ;;
					nomerge) body='[{{"number":1,"merged_at":null}}]' ;;
					*) body={_bash_single_quote(resp)} ;;
				esac
				printf '%s' "$body" | jq -c "$expr"
			}}
			export _STALL_MERGE_LEASE_QUEUE_PROGRESS_CACHE_FILE="{tmp}/queue.cache"
			: > "$_STALL_MERGE_LEASE_QUEUE_PROGRESS_CACHE_FILE"
			for b in main main release broken broken notarray nomerge nomerge 'bad..base' ''; do
				rc=0; out="$(_stall_merge_lease_queue_progress_minutes "$b")" || rc=$?
				echo "R base=[$b] out=[$out] rc=$rc"
			done
			""",
			cwd=tmp,
			extra_env={"GITHUB_REPOSITORY": "owner/repo"},
		)
		assert r.returncode == 0, r.stderr
		results = [ln for ln in r.stdout.splitlines() if ln.startswith("R ")]
		assert len(results) == 10, r.stdout
		for line in results[:3]:
			m = re.search(r"out=\[(\d+)\] rc=0", line)
			assert m and 29 <= int(m.group(1)) <= 31, (line, r.stdout)
		assert results[3:] == [
			"R base=[broken] out=[] rc=2",
			"R base=[broken] out=[] rc=2",
			"R base=[notarray] out=[] rc=2",
			"R base=[nomerge] out=[] rc=1",
			"R base=[nomerge] out=[] rc=1",
			"R base=[bad..base] out=[] rc=2",
			"R base=[] out=[] rc=2",
		], r.stdout
		logged = calls.read_text(encoding="utf-8").splitlines()
		assert logged == ["main", "release", "broken", "notarray", "nomerge"], logged


def test_label_age_is_cached_per_process():
	"""With the per-process cache file set, the same PR and label are read
	from GraphQL once; later calls reuse the cached labeled-at epoch."""
	import datetime

	when = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
	resp = json.dumps({"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": [
		{"createdAt": when, "label": {"name": "ai:merge-lease-wait"}},
	]}}}}})
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		calls = tmp / "calls.log"
		r = _invoke(
			body=f"""
			gh() {{ printf 'x\\n' >> "{calls}"; [ -n "${{GQL_FAIL:-}}" ] && return 1; printf '%s' {_bash_single_quote(resp)}; }}
			export _STALL_MERGE_LEASE_AGE_CACHE_FILE="{tmp}/age.cache"
			: > "$_STALL_MERGE_LEASE_AGE_CACHE_FILE"
			a="$(_stall_merge_lease_label_age_minutes 9402 ai:merge-lease-wait)"
			b="$(GQL_FAIL=1 _stall_merge_lease_label_age_minutes 9402 ai:merge-lease-wait)"
			echo "A=[$a] B=[$b]"
			""",
			cwd=tmp,
			extra_env={"GITHUB_REPOSITORY": "owner/repo"},
		)
		assert r.returncode == 0, r.stderr
		m = re.search(r"A=\[(\d+)\] B=\[(\d+)\]", r.stdout)
		assert m and 29 <= int(m.group(1)) <= 31 and 29 <= int(m.group(2)) <= 31, (r.stdout, r.stderr)
		assert calls.read_text(encoding="utf-8").count("x") == 1, calls.read_text(encoding="utf-8")


def test_stall_judge_pick_prefers_lower_numbered_timeline_implementation_pr():
	"""Two open implementation PRs: #100 found only on the timeline (body
	closes the issue) and #200 on `ai/issue-<n>`. The pick must be #100,
	the PR close_linked_pr reaches first."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		r = _invoke(
			body=_PICK_FETCH_STUB + f"""
			ISSUE=55
			CROSS_REF_PR_NUMBERS="100"
			CROSS_REF_LAST=100
			export GH_PR_LIST_HEAD_JSON='[{{"number":200}}]'
			export GH_PR_LIST_SEARCH_JSON='[]'
			PR_JSON_MAP[100]={_bash_single_quote(_pr_payload(100, "open", "feature/manual", "Fixes #55"))}
			PR_JSON_MAP[200]={_bash_single_quote(_pr_payload(200, "open", "ai/issue-55"))}
			""" + _PICK_REPORT,
			cwd=tmp,
		)
		assert r.returncode == 0, r.stderr
		assert "PICK=100 SRC=implementation CANDS=[100,200]" in r.stdout, (r.stdout, r.stderr)


def test_hold_reason_honours_custom_label_and_invalid_max():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp)
		payload = _pr_payload(5, "open", "ai/issue-5", labels=["custom:lease"])
		r = _hold(tmp, payload, "10", extra="export MERGE_LEASE_WAIT_LABEL=custom:lease\n")
		assert "HOLD=[merge_lease_wait]" in r.stdout, r.stdout
		r = _hold(tmp, payload, "10")
		assert "HOLD=[]" in r.stdout, r.stdout
		r = _hold(
			tmp,
			_pr_payload(5, "open", "ai/issue-5", labels=["ai:merge-lease-wait"]),
			"100",
			extra="export STALL_MERGE_LEASE_WAIT_MAX_MINUTES=abc\n",
		)
		assert "HOLD=[merge_lease_wait]" in r.stdout, r.stdout
		assert "STALL_MERGE_LEASE_WAIT_MAX_MINUTES is not a non-negative integer; using 1440." in r.stderr, r.stderr


def test_stall_judge_diagnostics_carry_linked_pr_source_and_candidates():
	"""Both diagnostics builders in invoke_stall_judge add the new keys and
	keep the existing linked_pr object."""
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	start = text.index("\ninvoke_stall_judge() {")
	body = text[start : text.index("\n}\n", start)]
	assert "_stall_judge_pick_linked_pr \"${issue_num}\"" in body
	assert body.count("linked_pr_source: $linked_pr_source") == 2, body.count("linked_pr_source: $linked_pr_source")
	assert body.count("linked_pr_candidates: $linked_pr_candidates") == 2
	assert body.count("linked_pr: {") == 2


# ---------------------------------------------------------------------------
# Gap 3: implement.yml "Safety check for existing PR" — false-positive guard
#
# Regression for a consumer-side reproduction (bitsafe.io issue #141 stuck in
# /approved ↔ stall-recovery loop because the safety check used
# `gh pr list --search "issue:${ISSUE_NUMBER}"`. GitHub has no `issue:`
# PR-search qualifier, so the query degraded to fuzzy text match and returned
# any open PR whose body or comments contained the digit string — including
# unrelated PRs whose Copilot review comments referenced a migration line
# number that happened to match the issue number). The fix mirrors plan.yml's
# "Skip when issue already has a PR" step: walk the issue timeline for
# `cross-referenced` events that point at OPEN PullRequests. The tests below
# extract the workflow step's run-block as text and exercise it under a
# minimal `gh` stub so a future revert to the buggy `--search` form is
# caught at CI.
# ---------------------------------------------------------------------------


def _workflow_step_block(workflow_path: Path, step_name: str) -> list[str]:
	lines = workflow_path.read_text(encoding="utf-8").splitlines()
	needle = f"- name: {step_name}"
	for idx, line in enumerate(lines):
		if line.strip() != needle:
			continue
		step_indent = len(line) - len(line.lstrip(" "))
		end = len(lines)
		for j in range(idx + 1, len(lines)):
			candidate = lines[j]
			if candidate.strip().startswith("- name:"):
				ind = len(candidate) - len(candidate.lstrip(" "))
				if ind == step_indent:
					end = j
					break
		return lines[idx:end]
	raise AssertionError(f"step not found in {workflow_path}: {step_name}")


def _extract_run_script(workflow_path: Path, step_name: str) -> str:
	"""Pull a `run: |` block out of a workflow step. Mirrors
	`tests/test_implement_post_codex_recovery.py:_extract_run_script`."""
	block = _workflow_step_block(workflow_path, step_name)
	run_idx = -1
	run_indent = 0
	for i, line in enumerate(block):
		if line.strip() == "run: |":
			run_idx = i
			run_indent = len(line) - len(line.lstrip(" "))
			break
	if run_idx == -1:
		raise AssertionError(f"step has no `run: |` block: {step_name}")
	out: list[str] = []
	for line in block[run_idx + 1 :]:
		if line.strip() == "":
			out.append("")
			continue
		ind = len(line) - len(line.lstrip(" "))
		if ind <= run_indent:
			break
		prefix = " " * (run_indent + 2)
		if line.startswith(prefix):
			out.append(line[len(prefix) :])
		else:
			out.append(line.lstrip())
	return "\n".join(out).rstrip() + "\n"


def _render_repository_expression(script: str, repository: str = "owner/repo") -> str:
	rendered = re.sub(
		r"\$\{\{\s*github\.repository\s*\}\}",
		repository,
		script,
	)
	assert "${{" not in rendered, f"unrendered GitHub expression(s) in script:\n{rendered}"
	return rendered


_GH_STUB_TIMELINE = """#!/usr/bin/env python3
# `gh` stub for the Gap-3 safety-check tests AND the create-PR recovery
# tests. Handles two subcommands:
#   * `gh api ... --jq <FILTER>`  — reads canned timeline JSON from
#     MOCK_GH_TIMELINE_JSON (or MOCK_GH_PULLS_JSON for `pulls` endpoints)
#     and applies <FILTER> via the host `jq`.
#   * `gh pr create ...`           — exits with MOCK_GH_PR_CREATE_EXIT_CODE
#     (default 1), optionally writing MOCK_GH_PR_CREATE_STDOUT / _STDERR.
# Any other invocation is rejected loudly so tests catch unintended
# `gh` calls instead of silently passing.
import os, sys, subprocess
args = sys.argv[1:]

if args and args[0] == "api":
	jq_filter = None
	endpoint = ""
	for i, a in enumerate(args):
		if a == "--jq" and i + 1 < len(args):
			jq_filter = args[i + 1]
			break
		if a.startswith("--jq="):
			jq_filter = a[len("--jq="):]
			break
	for a in args[1:]:
		if not a.startswith("-"):
			endpoint = a
			break
	# `repos/<slug>/pulls?...` (the conventional-head lookup) is served from
	# MOCK_GH_PULLS_JSON; every other endpoint keeps serving the timeline.
	if endpoint.startswith("repos/") and "/pulls" in endpoint:
		canned = os.environ.get("MOCK_GH_PULLS_JSON", "[]")
	else:
		canned = os.environ.get("MOCK_GH_TIMELINE_JSON", "[]")
	if jq_filter is None:
		sys.stdout.write(canned)
		sys.exit(0)
	proc = subprocess.run(
		["jq", "-r", jq_filter],
		input=canned,
		capture_output=True,
		text=True,
	)
	sys.stdout.write(proc.stdout)
	sys.stderr.write(proc.stderr)
	sys.exit(proc.returncode)

if len(args) >= 2 and args[0] == "pr" and args[1] == "create":
	# Optional call counter: with MOCK_GH_PR_CREATE_COUNTER_FILE set, every
	# call is counted, and MOCK_GH_PR_CREATE_FAIL_TIMES=<n> makes calls after
	# the n-th succeed with MOCK_GH_PR_CREATE_SUCCESS_STDOUT.
	counter_file = os.environ.get("MOCK_GH_PR_CREATE_COUNTER_FILE", "")
	if counter_file:
		try:
			with open(counter_file, encoding="utf-8") as fh:
				calls = int(fh.read().strip() or "0")
		except FileNotFoundError:
			calls = 0
		calls += 1
		with open(counter_file, "w", encoding="utf-8") as fh:
			fh.write(str(calls))
		fail_times = os.environ.get("MOCK_GH_PR_CREATE_FAIL_TIMES", "")
		if fail_times and calls > int(fail_times):
			sys.stdout.write(os.environ.get("MOCK_GH_PR_CREATE_SUCCESS_STDOUT", ""))
			sys.exit(0)
	stdout_text = os.environ.get("MOCK_GH_PR_CREATE_STDOUT", "")
	stderr_text = os.environ.get("MOCK_GH_PR_CREATE_STDERR", "")
	if stdout_text:
		sys.stdout.write(stdout_text)
	if stderr_text:
		sys.stderr.write(stderr_text)
	sys.exit(int(os.environ.get("MOCK_GH_PR_CREATE_EXIT_CODE", "1")))

sys.stderr.write(f"gh-stub: unsupported invocation: {args}\\n")
sys.exit(2)
"""


def _install_timeline_gh_stub(bin_dir: Path) -> None:
	if shutil.which("jq") is None:
		raise RuntimeError(
			"jq is required to run the Gap-3 safety-check tests "
			"(_GH_STUB_TIMELINE applies --jq filters via the host jq). "
			"Install jq (apt: `apt-get install jq`; brew: `brew install jq`) "
			"and re-run. GitHub-hosted CI runners ship jq preinstalled "
			"in the ubuntu-latest image; this guard exists for local "
			"dev environments and self-hosted runners."
		)
	bin_dir.mkdir(parents=True, exist_ok=True)
	gh_path = bin_dir / "gh"
	gh_path.write_text(_GH_STUB_TIMELINE, encoding="utf-8")
	gh_path.chmod(0o755)


def _run_safety_check(
	tmp: Path,
	issue_number: str,
	timeline: list[dict],
	pulls: list[dict] | None = None,
) -> tuple[subprocess.CompletedProcess, str, str]:
	"""Extract and execute the "Safety check for existing PR" step under a
	stubbed `gh`. Returns (proc, pr_exists_file_contents, github_output_contents).
	`pulls` is the canned paginated open-PR inventory (default: no open PRs)."""
	bin_dir = tmp / "bin"
	_install_timeline_gh_stub(bin_dir)

	script = _render_repository_expression(
		_extract_run_script(IMPLEMENT_WORKFLOW, "Safety check for existing PR")
	)
	script_path = tmp / "safety_check.sh"
	script_path.write_text(script, encoding="utf-8")

	pr_exists_file = tmp / "existing_prs.txt"
	github_output = tmp / "github_output"
	github_output.write_text("", encoding="utf-8")

	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
	env["ISSUE_NUMBER"] = issue_number
	env["PR_EXISTS_FILE"] = str(pr_exists_file)
	env["GITHUB_OUTPUT"] = str(github_output)
	env["MOCK_GH_TIMELINE_JSON"] = json.dumps(timeline)
	env["MOCK_GH_PULLS_JSON"] = json.dumps(pulls or [])

	proc = subprocess.run(
		["bash", str(script_path)],
		cwd=str(tmp),
		env=env,
		capture_output=True,
		text=True,
		timeout=30,
	)
	pr_exists = pr_exists_file.read_text(encoding="utf-8") if pr_exists_file.exists() else ""
	gh_out = github_output.read_text(encoding="utf-8")
	return proc, pr_exists, gh_out


PLAN_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "plan.yml"


def _run_plan_existing_pr_gate(
	tmp: Path,
	issue_number: str,
	timeline: list[dict],
	pulls: list[dict] | None = None,
) -> tuple[subprocess.CompletedProcess, str]:
	"""Extract and execute plan.yml's "Skip when issue already has a PR" step
	under the same stubbed `gh`. Returns (proc, github_env_contents) — the
	step signals a skip by appending `SKIP_PLAN=true` to $GITHUB_ENV."""
	bin_dir = tmp / "bin"
	_install_timeline_gh_stub(bin_dir)

	script = _render_repository_expression(
		_extract_run_script(PLAN_WORKFLOW, "Skip when issue already has a PR")
	)
	script_path = tmp / "plan_existing_pr_gate.sh"
	script_path.write_text(script, encoding="utf-8")

	github_env = tmp / "github_env"
	github_env.write_text("", encoding="utf-8")

	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
	env["ISSUE_NUMBER"] = issue_number
	env["GITHUB_ENV"] = str(github_env)
	env["MOCK_GH_TIMELINE_JSON"] = json.dumps(timeline)
	env["MOCK_GH_PULLS_JSON"] = json.dumps(pulls or [])

	proc = subprocess.run(
		["bash", str(script_path)],
		cwd=str(tmp),
		env=env,
		capture_output=True,
		text=True,
		timeout=30,
	)
	return proc, github_env.read_text(encoding="utf-8")


def _open_pr_xref(number: int, body: str = "") -> dict:
	"""A raw REST `cross-referenced` event pointing at an OPEN PR.

	`body` remains accepted for existing callers but is deliberately omitted:
	the production timeline payload does not contain the source PR body.
	"""
	_ = body
	return {
		"event": "cross-referenced",
		"source": {
			"issue": {
				"number": number,
				"html_url": f"https://github.com/owner/repo/pull/{number}",
				"state": "open",
				"pull_request": {"url": f"https://api.github.com/repos/owner/repo/pulls/{number}"},
			}
		},
	}


def _open_pr_on_head(number: int, head_ref: str) -> dict:
	"""One element of the open-pull inventory response."""
	return {
		"number": number,
		"html_url": f"https://github.com/owner/repo/pull/{number}",
		"state": "open",
		"head": {"ref": head_ref, "repo": {"owner": {"login": "owner"}}},
		"body": "",
	}


def _open_pr_with_body(number: int, body: str, head_ref: str = "feature/manual") -> dict:
	"""A full open-PR list payload with body and head metadata."""
	pull = _open_pr_on_head(number, head_ref)
	pull["body"] = body
	return pull


def test_safety_check_skips_text_only_mention():
	"""The original failure mode: a PR whose body or comments contain the
	issue's digit string (e.g. a Copilot review comment referencing line N
	of a migration file) but does NOT cross-reference the issue must NOT
	trigger the existing-PR skip. Reproduces the bitsafe.io#141 ↔ PR#135
	stall-recovery loop. The buggy `gh pr list --search "issue:${N}"` form
	would surface PR#135 here; the timeline-based form must not."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		# Timeline contains only events that should NOT count as a linked PR:
		# - a `labeled` event (irrelevant kind)
		# - a cross-reference to a different ISSUE (`pull_request` is null)
		# Critically, no cross-reference event for PR#135 — because PR#135
		# closes a different issue and only mentions "141" inside a review
		# comment, which does not generate a timeline cross-ref event on
		# issue #141.
		timeline = [
			{"event": "labeled", "label": {"name": "ai:awaiting-approval"}},
			{
				"event": "cross-referenced",
				"source": {
					"issue": {
						"number": 999,
						"html_url": "https://github.com/owner/repo/issues/999",
						"state": "open",
						"pull_request": None,
					}
				},
			},
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", f"expected empty PR_EXISTS_FILE; got: {pr_exists!r}"
		assert "existing_pr=false" in gh_out, gh_out
		assert "existing_pr=true" not in gh_out, gh_out


def test_safety_check_finds_real_cross_referenced_open_pr():
	"""A PR that genuinely implements the issue — it cross-references it
	(a `cross-referenced` event whose `source.issue.pull_request` is
	non-null) AND its body closes it ("Closes #N") — MUST be detected and
	surfaced in PR_EXISTS_FILE."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(200)]
		pulls = [_open_pr_with_body(200, "Implements the thing.\n\nCloses #141")]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline, pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "#200 https://github.com/owner/repo/pull/200" in pr_exists, pr_exists
		assert "existing_pr=true" in gh_out, gh_out


def test_safety_check_dedupes_multiple_cross_refs_to_same_pr():
	"""GitHub may emit more than one `cross-referenced` event for the same
	PR (PR creation, subsequent commits referencing the issue, manual
	'Linked issues' edits). The output must list each PR once."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		shared_pr = _open_pr_xref(200)
		timeline = [shared_pr, shared_pr, shared_pr]
		proc, pr_exists, gh_out = _run_safety_check(
			tmp, "141", timeline, pulls=[_open_pr_with_body(200, "Fixes #141")]
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		lines = [ln for ln in pr_exists.splitlines() if ln.strip()]
		assert lines == ["#200 https://github.com/owner/repo/pull/200"], lines
		assert "existing_pr=true" in gh_out, gh_out


def test_safety_check_ignores_closed_prs():
	"""A cross-referenced PR that is already CLOSED (merged or rejected) is
	not a blocking duplicate for a fresh implement run — the workflow
	must proceed. Without this filter, the existing-PR skip would loop
	forever on an issue whose previous attempt was merged but the issue
	never advanced."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [
			{
				"event": "cross-referenced",
				"source": {
					"issue": {
						"number": 199,
						"html_url": "https://github.com/owner/repo/pull/199",
						"state": "closed",
						"pull_request": {"url": "x", "merged_at": "2026-01-01T00:00:00Z"},
					}
				},
			},
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", f"closed PR must not block; got: {pr_exists!r}"
		assert "existing_pr=false" in gh_out, gh_out


def test_safety_check_ignores_cross_referenced_issues_not_prs():
	"""Cross-references to plain issues (not PRs) must be ignored — only
	`source.issue.pull_request != null` counts. Without this guard, an
	issue that got linked from another tracking issue's comment would
	trigger a skip."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [
			{
				"event": "cross-referenced",
				"source": {
					"issue": {
						"number": 42,
						"html_url": "https://github.com/owner/repo/issues/42",
						"state": "open",
						"pull_request": None,
					}
				},
			},
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", f"issue cross-ref must not block; got: {pr_exists!r}"
		assert "existing_pr=false" in gh_out, gh_out


def test_safety_check_ignores_mention_only_cross_referenced_pr():
	"""Issue #4073 regression: PR #4072 was a main-branch fix whose body cited
	#4073 as context ("tracked separately in #4073"). That mention produced
	a `cross-referenced` event, and the bare cross-reference count treated
	the open PR as the issue's own PR — planning was skipped three times in
	a row with no comment or label change until stall recovery re-issued
	the task. A mention-only PR (no closing keyword, not on the
	conventional `ai/issue-<N>` head) must NOT block, and must be logged."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(4072)]
		pulls = [
			_open_pr_with_body(
				4072,
				"The signal-permission gap is tracked separately in #141 and is not addressed here.\n\nRefs PR #4071",
			)
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline, pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", f"mention-only PR must not block; got: {pr_exists!r}"
		assert "existing_pr=false" in gh_out, gh_out
		assert "only mention issue #141" in proc.stdout, proc.stdout
		assert "#4072 https://github.com/owner/repo/pull/4072" in proc.stdout, proc.stdout


def test_safety_check_closing_keyword_requires_exact_issue_number():
	"""The gate matches the canonical short, qualified, and URL reference
	forms while rejecting near-miss issue numbers and unsupported colon forms
	(the same boundaries as _pr_json_closes_issue in the poller)."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(number) for number in range(300, 305)]
		pulls = [
			_open_pr_with_body(300, "Closes #1410"),
			_open_pr_with_body(301, "prefixes #141"),
			_open_pr_with_body(302, "Closes #141a"),
			_open_pr_with_body(303, "Closes: #141"),
			_open_pr_with_body(304, "Resolves: https://github.com/owner/repo/issues/141"),
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", timeline, pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", f"near-miss keywords must not block; got: {pr_exists!r}"
		assert "existing_pr=false" in gh_out, gh_out

	for body in (
		"Done.\n\nResolved #141.",
		"FIXED owner/repo#141 by rewriting the loop",
		"Closes https://github.com/owner/repo/issues/141",
	):
		with tempfile.TemporaryDirectory() as td:
			tmp = Path(td)
			proc, pr_exists, gh_out = _run_safety_check(
				tmp,
				"141",
				[_open_pr_xref(310)],
				pulls=[_open_pr_with_body(310, body)],
			)
			assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
			assert "#310 https://github.com/owner/repo/pull/310" in pr_exists, (body, pr_exists)
			assert "existing_pr=true" in gh_out, (body, gh_out)


def test_safety_check_finds_open_pr_on_conventional_head_branch():
	"""The issue's own implementation PR lives on `ai/issue-<N>`. Even when
	its cross-reference event is missing (edits, bot-authored PRs and
	merge-queue interactions have all been observed to suppress it), the
	open-PR inventory must still find it. A PR on `ai/issue-<N>-retry`
	or `ai/issue-<N>1` is not the conventional head and does not count."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		pulls = [
			_open_pr_on_head(400, "ai/issue-141"),
			_open_pr_on_head(401, "ai/issue-1411"),
			_open_pr_on_head(402, "ai/issue-141-retry"),
		]
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", [], pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		lines = [ln for ln in pr_exists.splitlines() if ln.strip()]
		assert lines == ["#400 https://github.com/owner/repo/pull/400"], lines
		assert "existing_pr=true" in gh_out, gh_out


def test_safety_check_ignores_fork_pr_on_conventional_head_branch():
	"""A fork can reuse the conventional branch name but is not the issue's
	implementation branch in the base repository."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		fork_pull = _open_pr_on_head(403, "ai/issue-141")
		fork_pull["head"]["repo"]["owner"]["login"] = "fork-owner"
		proc, pr_exists, gh_out = _run_safety_check(tmp, "141", [], pulls=[fork_pull])
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert pr_exists == "", pr_exists
		assert "existing_pr=false" in gh_out, gh_out


def test_safety_check_does_not_log_conventional_head_as_ignored_mention():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, pr_exists, gh_out = _run_safety_check(
			tmp,
			"141",
			[_open_pr_xref(404)],
			pulls=[_open_pr_with_body(404, "Tracked separately in #141", "ai/issue-141")],
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "#404 https://github.com/owner/repo/pull/404" in pr_exists, pr_exists
		assert "existing_pr=true" in gh_out, gh_out
		assert "only mention issue #141" not in proc.stdout, proc.stdout


def test_safety_check_dedupes_head_branch_and_closing_cross_ref():
	"""The same PR found by both lookups (on `ai/issue-<N>` AND closing the
	issue in its body) is listed once."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, pr_exists, gh_out = _run_safety_check(
			tmp,
			"141",
			[_open_pr_xref(400)],
			pulls=[_open_pr_with_body(400, "Closes #141", "ai/issue-141")],
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		lines = [ln for ln in pr_exists.splitlines() if ln.strip()]
		assert lines == ["#400 https://github.com/owner/repo/pull/400"], lines
		assert "existing_pr=true" in gh_out, gh_out


# ---------------------------------------------------------------------------
# plan.yml "Skip when issue already has a PR" — the gate that silently
# skipped planning for #4073 (see test_safety_check_ignores_mention_only_
# cross_referenced_pr for the incident). Same filter, same stub; the skip
# signal is `SKIP_PLAN=true` in $GITHUB_ENV plus the telemetry line that
# tests/test_phase_skip_gate_telemetry_contract.py pins.
# ---------------------------------------------------------------------------


def test_plan_gate_ignores_mention_only_cross_referenced_pr():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(4072)]
		pulls = [_open_pr_with_body(4072, "tracked separately in #4073 and is not addressed here.")]
		proc, github_env = _run_plan_existing_pr_gate(tmp, "4073", timeline, pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "SKIP_PLAN=true" not in github_env, github_env
		assert "AI_PHASE_GATE_V1 phase=plan gate=existing_pr_check" not in proc.stdout, proc.stdout
		assert "only mention issue #4073" in proc.stdout, proc.stdout
		assert "#4072 https://github.com/owner/repo/pull/4072" in proc.stdout, proc.stdout


def test_plan_gate_skips_on_closing_cross_referenced_pr():
	for closing_reference_body in (
		"Closes #4073",
		"Fixes owner/repo#4073",
		"Resolves https://github.com/owner/repo/issues/4073",
	):
		with tempfile.TemporaryDirectory() as td:
			tmp = Path(td)
			proc, github_env = _run_plan_existing_pr_gate(
				tmp,
				"4073",
				[_open_pr_xref(500)],
				pulls=[_open_pr_with_body(500, closing_reference_body)],
			)
			assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
			assert "SKIP_PLAN=true" in github_env, (closing_reference_body, github_env)
			assert "Issue #4073 already has at least one open PR. Skipping planning run." in proc.stdout, proc.stdout
			assert "#500 https://github.com/owner/repo/pull/500" in proc.stdout, proc.stdout
			assert (
				"AI_PHASE_GATE_V1 phase=plan gate=existing_pr_check reason=existing_pr outcome=skip issue=4073"
				in proc.stdout
			), proc.stdout


def test_plan_gate_skips_on_conventional_head_branch_pr():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		pulls = [_open_pr_on_head(600, "ai/issue-4073"), _open_pr_on_head(601, "ai/issue-40731")]
		proc, github_env = _run_plan_existing_pr_gate(tmp, "4073", [], pulls=pulls)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "SKIP_PLAN=true" in github_env, github_env
		assert "#600 https://github.com/owner/repo/pull/600" in proc.stdout, proc.stdout
		assert "#601" not in proc.stdout, proc.stdout


def test_plan_gate_ignores_fork_pr_on_conventional_head_branch():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		fork_pull = _open_pr_on_head(602, "ai/issue-4073")
		fork_pull["head"]["repo"]["owner"]["login"] = "fork-owner"
		proc, github_env = _run_plan_existing_pr_gate(tmp, "4073", [], pulls=[fork_pull])
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "SKIP_PLAN=true" not in github_env, github_env


def test_plan_gate_does_not_log_conventional_head_as_ignored_mention():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, github_env = _run_plan_existing_pr_gate(
			tmp,
			"4073",
			[_open_pr_xref(603)],
			pulls=[_open_pr_with_body(603, "Tracked separately in #4073", "ai/issue-4073")],
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "SKIP_PLAN=true" in github_env, github_env
		assert "#603 https://github.com/owner/repo/pull/603" in proc.stdout, proc.stdout
		assert "only mention issue #4073" not in proc.stdout, proc.stdout


def test_plan_gate_ignores_closed_prs_and_plain_issues():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		closed_pr = _open_pr_xref(700)
		closed_pr["source"]["issue"]["state"] = "closed"
		plain_issue = _open_pr_xref(701)
		plain_issue["source"]["issue"]["pull_request"] = None
		proc, github_env = _run_plan_existing_pr_gate(tmp, "4073", [closed_pr, plain_issue])
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert "SKIP_PLAN=true" not in github_env, github_env


def test_plan_gate_fails_closed_when_timeline_lookup_errors():
	"""plan.yml runs the gate under `set -euo pipefail` with no fail-open:
	a failing timeline call fails the step (unchanged from the previous
	gate), so a transient API error is visible instead of planning twice."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		bin_dir = tmp / "bin"
		bin_dir.mkdir(parents=True, exist_ok=True)
		gh_path = bin_dir / "gh"
		gh_path.write_text("#!/usr/bin/env bash\necho 'gh: HTTP 500' >&2\nexit 1\n", encoding="utf-8")
		gh_path.chmod(0o755)
		script = _render_repository_expression(
			_extract_run_script(PLAN_WORKFLOW, "Skip when issue already has a PR")
		)
		script_path = tmp / "plan_existing_pr_gate.sh"
		script_path.write_text(script, encoding="utf-8")
		github_env = tmp / "github_env"
		github_env.write_text("", encoding="utf-8")
		env = os.environ.copy()
		env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
		env["ISSUE_NUMBER"] = "4073"
		env["GITHUB_ENV"] = str(github_env)
		proc = subprocess.run(
			["bash", str(script_path)], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=30
		)
		assert proc.returncode != 0, proc.stdout
		assert "SKIP_PLAN=true" not in github_env.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Site 2: "Create Pull Request" step's post-`gh pr create`-failure recovery
#
# When `gh pr create` fails — typically because a concurrent runner raced
# and already created a PR on the same head branch — the recovery branch
# first queries the conventional `ai/issue-<N>` head, then falls back to
# an OPEN cross-referenced PR whose body closes the issue. It exits 0 with
# `pr_url=<URL>` if one is found and exits 1 otherwise.
#
# This is the symmetric pair of Site 1's safety check, but with a
# different output shape (bare URL written to GITHUB_OUTPUT, not the
# `#N URL` line format) and a different control-flow context (nested
# inside the `if ! gh pr create` failure branch). The tests below
# exercise the full step under a stubbed `gh` that forces
# `gh pr create` to fail and replays canned pull/timeline JSON.
# ---------------------------------------------------------------------------


def _run_create_pr_recovery(
	tmp: Path,
	issue_number: str,
	timeline: list[dict],
	*,
	recovery_pulls: list[dict] | None = None,
	gh_pr_create_stderr: str = "PR exists for head branch",
	pr_create_fail_times: int | None = None,
	pr_create_success_stdout: str = "",
) -> tuple[subprocess.CompletedProcess, str]:
	"""Extract and execute the "Create Pull Request" step under a stubbed
	`gh` that forces `gh pr create` to fail (to enter the recovery path)
	and replays the supplied timeline and open-PR inventory responses.
	`pr_create_fail_times=<n>` lets calls after the n-th succeed with
	`pr_create_success_stdout`. Every `gh pr create` call is counted in
	`<tmp>/pr_create_calls`; `sleep` is stubbed out so retries are instant.
	Returns (proc, github_output_contents)."""
	bin_dir = tmp / "bin"
	_install_timeline_gh_stub(bin_dir)
	sleep_stub = bin_dir / "sleep"
	sleep_stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	sleep_stub.chmod(0o755)

	# The step references `${{ github.repository }}` in two places
	# (gh pr create --repo and the timeline URL). Render to a literal.
	script = _render_repository_expression(
		_extract_run_script(IMPLEMENT_WORKFLOW, "Create Pull Request")
	)
	script_path = tmp / "create_pr.sh"
	script_path.write_text(script, encoding="utf-8")

	runtime_dir = tmp / "runtime"
	runtime_dir.mkdir(parents=True, exist_ok=True)
	issue_url = f"https://github.com/owner/repo/issues/{issue_number}"
	pr_body_dir = runtime_dir / "pr-body-lint"
	pr_body_dir.mkdir(parents=True, exist_ok=True)
	(pr_body_dir / "title.txt").write_text(
		f"AI implementation for issue #{issue_number}\n",
		encoding="utf-8",
	)
	(pr_body_dir / "body.txt").write_text(
		f"Automated implementation. Closes {issue_url}\n",
		encoding="utf-8",
	)
	github_output = tmp / "github_output"
	github_output.write_text("", encoding="utf-8")

	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
	env["ISSUE_NUMBER"] = issue_number
	env["ISSUE_URL"] = issue_url
	env["TARGET_BRANCH"] = f"ai/issue-{issue_number}"
	env["PR_BASE_BRANCH"] = "main"
	env["IS_SMOKE_TEST"] = "false"
	env["RUNTIME_DIR"] = str(runtime_dir)
	env["GITHUB_OUTPUT"] = str(github_output)
	env["GH_TOKEN"] = "test-token"
	env["MOCK_GH_TIMELINE_JSON"] = json.dumps(timeline)
	env["MOCK_GH_PULLS_JSON"] = json.dumps(recovery_pulls or [])
	env["MOCK_GH_PR_CREATE_EXIT_CODE"] = "1"
	env["MOCK_GH_PR_CREATE_STDERR"] = gh_pr_create_stderr
	env["MOCK_GH_PR_CREATE_COUNTER_FILE"] = str(tmp / "pr_create_calls")
	if pr_create_fail_times is not None:
		env["MOCK_GH_PR_CREATE_FAIL_TIMES"] = str(pr_create_fail_times)
		env["MOCK_GH_PR_CREATE_SUCCESS_STDOUT"] = pr_create_success_stdout

	proc = subprocess.run(
		["bash", str(script_path)],
		cwd=str(tmp),
		env=env,
		capture_output=True,
		text=True,
		timeout=30,
	)
	assert "PR creation failed." in proc.stdout, (
		"create-PR recovery helper did not reach the gh pr create recovery path; "
		f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
	)
	gh_out = github_output.read_text(encoding="utf-8")
	return proc, gh_out


def test_create_pr_recovery_finds_existing_linked_open_pr():
	"""Recovery path's happy case: `gh pr create` raced and lost; the
	timeline shows a cross-referenced OPEN PR whose body closes the issue using
	any canonical reference form; recovery must return that PR URL."""
	for closing_reference_body in (
		"Closes #141",
		"Fixes owner/repo#141",
		"Resolves https://github.com/owner/repo/issues/141",
	):
		with tempfile.TemporaryDirectory() as td:
			tmp = Path(td)
			timeline = [_open_pr_xref(200)]
			proc, gh_out = _run_create_pr_recovery(
				tmp,
				"141",
				timeline,
				recovery_pulls=[_open_pr_with_body(200, closing_reference_body)],
			)
			assert proc.returncode == 0, (
				f"recovery should succeed for {closing_reference_body!r}; "
				f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
			)
			assert "pr_url=https://github.com/owner/repo/pull/200" in gh_out, gh_out


def test_create_pr_recovery_exits_1_when_timeline_empty():
	"""No linked PR on the timeline → recovery cannot find an existing PR,
	must exit 1 (the workflow surfaces the failure rather than silently
	advancing on stale state)."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, gh_out = _run_create_pr_recovery(tmp, "141", [])
		assert proc.returncode == 1, (
			f"recovery should exit 1 with empty timeline; rc={proc.returncode}\n"
			f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=" not in gh_out, gh_out


def test_create_pr_recovery_skips_text_only_mention():
	"""The Site-1 false-positive case applies here too: a timeline whose
	only events are `labeled` or cross-refs to other ISSUES (not PRs)
	must not be treated as "linked PR exists". Recovery exits 1."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [
			{"event": "labeled", "label": {"name": "ai:awaiting-approval"}},
			{
				"event": "cross-referenced",
				"source": {
					"issue": {
						"number": 999,
						"html_url": "https://github.com/owner/repo/issues/999",
						"state": "open",
						"pull_request": None,
					}
				},
			},
		]
		proc, gh_out = _run_create_pr_recovery(tmp, "141", timeline)
		assert proc.returncode == 1, (
			f"text-only mention must not satisfy recovery; rc={proc.returncode}\n"
			f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=" not in gh_out, gh_out


def test_create_pr_recovery_ignores_mention_only_cross_referenced_pr():
	"""An unrelated open PR with `Refs #N` must not be adopted after
	`gh pr create` fails."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(199)]
		proc, gh_out = _run_create_pr_recovery(
			tmp,
			"141",
			timeline,
			recovery_pulls=[_open_pr_with_body(199, "Tracked separately in #141. Refs #141")],
		)
		assert proc.returncode == 1, (
			f"mention-only PR must not satisfy recovery; stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=" not in gh_out, gh_out


def test_create_pr_recovery_prefers_conventional_head_over_mention_only_xref():
	"""If another runner creates the exact-head PR, recovery must select it
	instead of an older mention-only cross-reference."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [_open_pr_xref(199)]
		recovery_pulls = [
			_open_pr_with_body(199, "Tracked separately in #141. Refs #141"),
			_open_pr_on_head(200, "ai/issue-141"),
		]
		proc, gh_out = _run_create_pr_recovery(
			tmp, "141", timeline, recovery_pulls=recovery_pulls
		)
		assert proc.returncode == 0, (
			f"exact-head recovery should succeed; stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=https://github.com/owner/repo/pull/200" in gh_out, gh_out
		assert "pull/199" not in gh_out, gh_out
		pr_url_lines = [ln for ln in gh_out.splitlines() if ln.startswith("pr_url=")]
		assert len(pr_url_lines) == 1, pr_url_lines


def test_create_pr_recovery_ignores_fork_pr_on_target_branch():
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		fork_pull = _open_pr_on_head(201, "ai/issue-141")
		fork_pull["head"]["repo"]["owner"]["login"] = "fork-owner"
		proc, gh_out = _run_create_pr_recovery(
			tmp, "141", [], recovery_pulls=[fork_pull]
		)
		assert proc.returncode == 1, (
			f"fork PR must not satisfy recovery; stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=" not in gh_out, gh_out


def test_create_pr_recovery_ignores_closed_pr():
	"""A closed/merged cross-referenced PR must not satisfy recovery —
	the goal is to find an OPEN PR to redirect to, not to point at a
	merged historical artifact."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		closed_pr = _open_pr_xref(199)
		closed_pr["source"]["issue"]["state"] = "closed"
		timeline = [closed_pr]
		proc, gh_out = _run_create_pr_recovery(tmp, "141", timeline)
		assert proc.returncode == 1, (
			f"closed PR must not satisfy recovery; rc={proc.returncode}\n"
			f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=" not in gh_out, gh_out


def test_create_pr_recovery_picks_first_open_pr_when_multiple_present():
	"""When multiple OPEN PRs cross-reference the issue (rare but
	possible — e.g. a stale human-authored PR alongside a fresh
	orchestrator-created one, both still open), recovery must pin
	deterministically to a single URL. The candidate loop stops on the
	first closing-keyword cross-reference, so the FIRST matching event wins.
	This test guards against a regression that would write multiple
	`pr_url=<URL>` lines to $GITHUB_OUTPUT, which the GHA spec treats
	as later-line-wins for the same output key — silently changing
	which PR the caller redirects to."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		timeline = [
			_open_pr_xref(200),
			_open_pr_xref(201),
		]
		proc, gh_out = _run_create_pr_recovery(
			tmp,
			"141",
			timeline,
			recovery_pulls=[
				_open_pr_with_body(200, "Closes #141"),
				_open_pr_with_body(201, "Fixes #141"),
			],
		)
		assert proc.returncode == 0, (
			f"recovery should succeed; stderr: {proc.stderr}\nstdout: {proc.stdout}"
		)
		assert "pr_url=https://github.com/owner/repo/pull/200" in gh_out, gh_out
		assert "pr_url=https://github.com/owner/repo/pull/201" not in gh_out, gh_out
		# Exactly one pr_url line — broaden-selection regression guard.
		pr_url_lines = [ln for ln in gh_out.splitlines() if ln.startswith("pr_url=")]
		assert len(pr_url_lines) == 1, pr_url_lines


_GRAPHQL_TRANSIENT_STDERR = (
	"pull request create failed: GraphQL: Something went wrong while executing "
	"your query on 2026-10-23T10:31:26Z. Please include "
	"`3402:44388:25AC187:7A4532A:6ADB377E` when reporting this issue.\n"
)


def _pr_create_calls(tmp: Path) -> int:
	return int((tmp / "pr_create_calls").read_text(encoding="utf-8").strip() or "0")


def test_create_pr_retries_transient_graphql_error_then_succeeds():
	"""Release run 39926633796: `gh pr create` hit GitHub's transient
	"Something went wrong while executing your query" error, no PR existed,
	and the run failed. The step must retry the create and report the URL
	of the PR the retry opened."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, gh_out = _run_create_pr_recovery(
			tmp,
			"7956",
			[],
			gh_pr_create_stderr=_GRAPHQL_TRANSIENT_STDERR,
			pr_create_fail_times=2,
			pr_create_success_stdout="https://github.com/owner/repo/pull/8000\n",
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert _pr_create_calls(tmp) == 3
		assert "pr_url=https://github.com/owner/repo/pull/8000" in gh_out, gh_out
		assert proc.stdout.count("outcome=retry reason=transient") == 2, proc.stdout
		assert "outcome=give_up" not in proc.stdout, proc.stdout


def test_create_pr_gives_up_after_bounded_transient_retries():
	"""A transient error that never clears stops after three attempts and
	fails the step instead of looping."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, gh_out = _run_create_pr_recovery(
			tmp, "7956", [], gh_pr_create_stderr="HTTP 502: Bad Gateway (https://api.github.com/graphql)\n"
		)
		assert proc.returncode == 1, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert _pr_create_calls(tmp) == 3
		assert "pr_url=" not in gh_out, gh_out
		assert "attempt=3/3 outcome=give_up reason=no_existing_pr" in proc.stdout, proc.stdout


def test_create_pr_retries_go_http_header_timeout_and_bare_eof():
	"""Go HTTP client errors `gh` emits (`timeout awaiting response headers`,
	a bare `EOF` after the request URL) are transient and must be retried."""
	for stderr_text in (
		"Post \"https://example.invalid/graphql\": net/http: timeout awaiting response headers\n",
		"Post \"https://example.invalid/graphql\": EOF\n",
	):
		with tempfile.TemporaryDirectory() as td:
			tmp = Path(td)
			proc, gh_out = _run_create_pr_recovery(
				tmp,
				"7956",
				[],
				gh_pr_create_stderr=stderr_text,
				pr_create_fail_times=1,
				pr_create_success_stdout="https://github.com/owner/repo/pull/8001\n",
			)
			assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
			assert _pr_create_calls(tmp) == 2, stderr_text
			assert "pr_url=https://github.com/owner/repo/pull/8001" in gh_out, gh_out


def test_create_pr_does_not_retry_non_transient_error():
	"""A deterministic error (here: nothing to merge) fails on the first
	attempt; retrying it would only add delay."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, gh_out = _run_create_pr_recovery(
			tmp,
			"7956",
			[],
			gh_pr_create_stderr=(
				"pull request create failed: GraphQL: No commits between main and "
				"ai/issue-7956 (createPullRequest)\n"
			),
		)
		assert proc.returncode == 1, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert _pr_create_calls(tmp) == 1
		assert "outcome=retry" not in proc.stdout, proc.stdout
		assert "attempt=1/3 outcome=give_up" in proc.stdout, proc.stdout


def test_create_pr_transient_error_reuses_pr_that_landed_instead_of_retrying():
	"""If the create actually landed despite the transient error, the
	recovery lookup finds the PR on the head branch and reuses it; the
	step must not call `gh pr create` again."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		proc, gh_out = _run_create_pr_recovery(
			tmp,
			"7956",
			[],
			recovery_pulls=[_open_pr_with_body(8000, "Closes #7956", head_ref="ai/issue-7956")],
			gh_pr_create_stderr=_GRAPHQL_TRANSIENT_STDERR,
		)
		assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
		assert _pr_create_calls(tmp) == 1
		assert "pr_url=https://github.com/owner/repo/pull/8000" in gh_out, gh_out
		assert "outcome=retry" not in proc.stdout, proc.stdout


def test_implement_workflow_does_not_use_buggy_search_form():
	"""Belt-and-braces: scan implement.yml for the historic buggy pattern.
	If a future change reverts to `gh pr list --search "issue:${N}"` (or any
	`--search issue:...` variant — including single-quoted, unquoted, or
	`--search=` syntax), this test fails with a clear pointer to the
	regression. The literal `issue:` substring is allowed inside YAML
	comments (those document why the form is buggy)."""
	# Match `gh pr list` followed (anywhere on the same line) by
	# `--search` with optional `=` and optional surrounding whitespace,
	# followed by an optional opening quote (single or double) and the
	# `issue:` token. Catches:
	#   --search "issue:..."     (double-quoted, the original form)
	#   --search 'issue:...'     (single-quoted)
	#   --search issue:...       (unquoted, bash treats as single token)
	#   --search="issue:..."     (= syntax)
	#   --search='issue:...'     (= + single-quote)
	#   --search=issue:...       (= + unquoted)
	# Case-insensitive on the `gh pr list` prefix because YAML allows
	# weird casing in rare authoring styles.
	buggy_pattern = re.compile(
		r"\bgh\s+pr\s+list\b.*?--search[\s=]+[\"']?issue:",
		re.IGNORECASE,
	)
	text = IMPLEMENT_WORKFLOW.read_text(encoding="utf-8")
	for lineno, line in enumerate(text.splitlines(), start=1):
		stripped = line.lstrip()
		if stripped.startswith("#"):
			continue
		if buggy_pattern.search(stripped):
			raise AssertionError(
				f"{IMPLEMENT_WORKFLOW.name}:{lineno} reverted to buggy "
				f"`gh pr list --search issue:...` form (any quoting). "
				f"GitHub has no `issue:` PR-search qualifier; use the "
				f"issue timeline cross-reference API instead. See "
				f"plan.yml's \"Skip when issue already has a PR\" step "
				f"for precedent.\n  matched line: {line.rstrip()}"
			)


# ---------------------------------------------------------------------------
# Issue #9986: the stall judge resolves the issue's implementation PR first
# (_stall_judge_resolve_linked_pr). The #9212 incident: the last
# cross-reference was a docs/plans-only PR (#9478) filed after the merged
# implementation PR (#9262) on ai/issue-9212, and the judge reasoned about
# the plan PR.
# ---------------------------------------------------------------------------


_RESOLVER_FUNCTIONS = (
	"_issue_cross_ref_pr_number_last",
	"_pr_json_closes_issue",
	"_pr_json_implements_issue",
	"_pr_json_is_issue_implementation_pr",
	"_pr_files_all_under_docs_plans",
	"_stall_judge_resolve_linked_pr",
)


def _extract_poller_function(name: str) -> str:
	lines = POLLER_SCRIPT.read_text(encoding="utf-8").splitlines()
	for idx, line in enumerate(lines):
		if line.startswith(f"{name}()"):
			out = []
			for body_line in lines[idx:]:
				out.append(body_line)
				if body_line == "}":
					return "\n".join(out) + "\n"
	raise AssertionError(f"function not found in poller: {name}")


_RESOLVER_HARNESS = r"""
set -uo pipefail
source ./resolver.sh
gh_retry() { "$@"; }
_review_run_default_branch() { echo main; }
_linked_prs_by_branch_name() { echo "branch $1" >> "${CALL_LOG}"; printf '%s\n' ${BRANCH_PRS:-}; }
_issue_timeline_with_cross_refs_json() {
	echo "timeline $1" >> "${CALL_LOG}"
	[ "${TIMELINE_FAIL:-0}" = "1" ] && return 1
	printf '%s' "${TIMELINE_JSON:-[]}"
}
_fetch_pr_json() {
	echo "fetch $1" >> "${CALL_LOG}"
	if [ -f "${PR_DIR}/$1.json" ]; then cat "${PR_DIR}/$1.json"; else echo '{}'; fi
}
gh() {
	if [ "${1:-}" = "api" ] && [[ "${2:-}" == *"/files?per_page=100" ]]; then
		local n="${2%/files*}"
		n="${n##*/}"
		echo "files ${n}" >> "${CALL_LOG}"
		[ -f "${PR_DIR}/${n}.files.json" ] || return 1
		cat "${PR_DIR}/${n}.files.json"
		return 0
	fi
	echo "gh-unexpected $*" >> "${CALL_LOG}"
	return 1
}
for _call in $(seq 1 "${RESOLVE_CALLS:-1}"); do
	_stall_judge_resolve_linked_pr "${ISSUE_NUM}"
done
if [ -n "${STALL_JUDGE_LINKED_PR_JSON:-}" ]; then
	_json_num="$(printf '%s' "${STALL_JUDGE_LINKED_PR_JSON}" | jq -r '.number')"
else
	_json_num="none"
fi
echo "RESULT num=${STALL_JUDGE_LINKED_PR_NUM:-none} json=${_json_num}"
"""


def _xref(number: int) -> dict:
	return {
		"event": "cross-referenced",
		"source": {"issue": {"number": number, "state": "closed", "pull_request": {"url": f"x/{number}"}}},
	}


def _pr(number: int, head_ref: str, body: str = "", changed_files: int = 3, state: str = "closed") -> dict:
	return {
		"number": number,
		"state": state,
		"head": {"ref": head_ref, "sha": "a" * 40},
		"base": {"ref": "main"},
		"body": body,
		"changed_files": changed_files,
	}


def _resolve(
	issue: int,
	prs: dict[int, dict],
	timeline: list[int],
	*,
	files: dict[int, list] | None = None,
	branch_prs: str = "",
	env: dict[str, str] | None = None,
	calls: int = 1,
) -> tuple[subprocess.CompletedProcess, list[str]]:
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		(tmp / "resolver.sh").write_text(
			"\n".join(_extract_poller_function(name) for name in _RESOLVER_FUNCTIONS), encoding="utf-8"
		)
		pr_dir = tmp / "prs"
		pr_dir.mkdir()
		for number, pr_json in prs.items():
			(pr_dir / f"{number}.json").write_text(json.dumps(pr_json), encoding="utf-8")
		for number, names in (files or {}).items():
			(pr_dir / f"{number}.files.json").write_text(
				json.dumps([
					name if isinstance(name, dict) else {"filename": name, "status": "added"} for name in names
				]),
				encoding="utf-8",
			)
		call_log = tmp / "calls.log"
		call_log.write_text("", encoding="utf-8")
		run_env = {
			"ISSUE_NUM": str(issue),
			"PR_DIR": str(pr_dir),
			"CALL_LOG": str(call_log),
			"TIMELINE_JSON": json.dumps([_xref(n) for n in timeline]),
			"BRANCH_PRS": branch_prs,
			"RESOLVE_CALLS": str(calls),
		}
		run_env.update(env or {})
		proc = _run_bash(_RESOLVER_HARNESS, cwd=tmp, env=run_env)
		return proc, [ln for ln in call_log.read_text(encoding="utf-8").splitlines() if ln]


def _linked_pr_line(proc: subprocess.CompletedProcess) -> str:
	lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("STALL_JUDGE_LINKED_PR ")]
	assert lines, proc.stdout + proc.stderr
	return lines[-1]


def test_stall_judge_prefers_implementation_pr_over_plan_doc_xref():
	"""#9212 shape: merged #9262 on ai/issue-9212, then a docs/plans-only
	#9478 cross-referenced last. The judge must reason about #9262 and reuse
	its fetched JSON; the docs-only PR is counted as skipped when it claims
	the issue, and rejected by the predicate when it only mentions it."""
	for plan_body, skipped in (
		("Plan for the follow-up work. Fixes #9212", 1),
		("Plan for the follow-up work. Refs #9212", 0),
	):
		prs = {
			9262: _pr(9262, "ai/issue-9212", "Automated implementation.", changed_files=12),
			9478: _pr(9478, "claude/write-plan-pipeline-human-wait-elimination", plan_body, changed_files=1, state="open"),
		}
		proc, calls = _resolve(
			9212, prs, [9262, 9478], files={9478: ["docs/plans/pipeline-human-wait-elimination-plan.md"]}
		)
		assert proc.returncode == 0, proc.stderr
		line = _linked_pr_line(proc)
		assert line == (
			f"STALL_JUDGE_LINKED_PR issue=9212 pr=9262 source=cross_ref_impl skipped_docs_plans={skipped}"
		), (plan_body, line)
		assert "RESULT num=9262 json=9262" in proc.stdout, proc.stdout
		# The ai/issue-<n> PR is never docs-checked.
		assert "files 9262" not in calls, calls


def test_stall_judge_picks_open_branch_pr_without_timeline():
	prs = {9300: _pr(9300, "ai/issue-9212", state="open")}
	proc, calls = _resolve(9212, prs, [9478], branch_prs="9300")
	assert proc.returncode == 0, proc.stderr
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=9212 pr=9300 source=branch skipped_docs_plans=0"
	assert "RESULT num=9300 json=9300" in proc.stdout
	assert not any(c.startswith("timeline") for c in calls), calls


def test_stall_judge_uses_last_xref_when_only_mentions_exist():
	prs = {
		500: _pr(500, "claude/tooling-a", "Refs #77", changed_files=2),
		501: _pr(501, "claude/tooling-b", "Refs #77", changed_files=2),
	}
	files = {500: ["scripts/a.sh", "docs/plans/x.md"], 501: ["scripts/b.sh"]}
	proc, _ = _resolve(77, prs, [501, 500], files=files)
	assert proc.returncode == 0, proc.stderr
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=500 source=cross_ref_last skipped_docs_plans=0"
	assert "RESULT num=500 json=500" in proc.stdout


def test_stall_judge_takes_no_pr_when_every_xref_is_docs_only():
	prs = {
		600: _pr(600, "claude/plan-a", "Closes #77", changed_files=1),
		601: _pr(601, "claude/plan-b", "Refs #77", changed_files=2),
	}
	files = {600: ["docs/plans/a.md"], 601: ["docs/plans/b.md", "docs/plans/c.md"]}
	proc, calls = _resolve(77, prs, [600, 601], files=files, calls=2)
	assert proc.returncode == 0, proc.stderr
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=none source=none skipped_docs_plans=2"
	assert "RESULT num=none json=none" in proc.stdout
	# The file lists are cached per tick: two resolutions, one read per PR.
	assert sorted(c for c in calls if c.startswith("files")) == ["files 600", "files 601"], calls


def test_stall_judge_keeps_candidate_when_files_read_fails():
	prs = {700: _pr(700, "claude/fix", "Closes #77", changed_files=2)}
	proc, calls = _resolve(77, prs, [700])
	assert proc.returncode == 0, proc.stderr
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=700 source=cross_ref_impl skipped_docs_plans=0"
	assert "files 700" in calls


def test_stall_judge_skips_files_read_for_large_or_empty_change_sets():
	for changed in (0, 101):
		prs = {710: _pr(710, "claude/fix", "Closes #77", changed_files=changed)}
		proc, calls = _resolve(77, prs, [710], files={710: ["docs/plans/x.md"]})
		assert _linked_pr_line(proc).startswith("STALL_JUDGE_LINKED_PR issue=77 pr=710 "), proc.stdout
		assert not any(c.startswith("files") for c in calls), calls


def test_stall_judge_keeps_docs_only_pr_on_issue_branch():
	prs = {800: _pr(800, "ai/issue-77", "Automated implementation.", changed_files=1)}
	proc, calls = _resolve(77, prs, [800], files={800: ["docs/plans/x.md"]})
	assert proc.returncode == 0, proc.stderr
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=800 source=cross_ref_impl skipped_docs_plans=0"
	assert not any(c.startswith("files") for c in calls), calls


def test_stall_judge_rename_out_of_docs_plans_is_not_docs_only():
	"""A file moved into docs/plans/ from elsewhere changes more than plans,
	so the PR stays a candidate."""
	prs = {820: _pr(820, "claude/move", "Closes #77", changed_files=1)}
	proc, _ = _resolve(77, prs, [820], files={820: ["docs/plans/moved.md"]})
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=none source=none skipped_docs_plans=1"
	renamed = {"filename": "docs/plans/moved.md", "previous_filename": "scripts/old.sh", "status": "renamed"}
	proc, _ = _resolve(77, prs, [820], files={820: [renamed]})
	assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=77 pr=820 source=cross_ref_impl skipped_docs_plans=0"


def test_stall_judge_switch_off_restores_last_cross_reference():
	prs = {
		9262: _pr(9262, "ai/issue-9212", changed_files=12),
		9478: _pr(9478, "claude/write-plan", "Refs #9212", changed_files=1),
	}
	for value in ("false", "FALSE"):
		proc, calls = _resolve(
			9212, prs, [9262, 9478], files={9478: ["docs/plans/x.md"]},
			branch_prs="9262", env={"STALL_PR_RESOLVE_IMPLEMENTATION_FIRST_ENABLED": value},
		)
		assert proc.returncode == 0, proc.stderr
		assert _linked_pr_line(proc) == "STALL_JUDGE_LINKED_PR issue=9212 pr=9478 source=legacy skipped_docs_plans=0"
		# The caller fetches the PR as before.
		assert "RESULT num=9478 json=none" in proc.stdout
		assert not any(c.startswith(("fetch", "branch", "files")) for c in calls), calls


def test_invoke_stall_judge_uses_resolver_and_reuses_pr_json():
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	body = script.split("\ninvoke_stall_judge() {\n", 1)[1].split("\n}\n", 1)[0]
	assert '_stall_judge_resolve_linked_pr "${issue_num}" || true' in body
	assert 'linked_pr="${STALL_JUDGE_LINKED_PR_NUM:-}"' in body
	assert 'linked_pr_json="${STALL_JUDGE_LINKED_PR_JSON}"' in body
	assert "_issue_cross_ref_pr_number_last" not in body
	# The resolver must run in the main shell, not in a command substitution.
	assert "$(_stall_judge_resolve_linked_pr" not in body
	assert 'STALL_PR_RESOLVE_IMPLEMENTATION_FIRST_ENABLED="${STALL_PR_RESOLVE_IMPLEMENTATION_FIRST_ENABLED:-true}"' in script


# ---------------------------------------------------------------------------
# Direct-invocation entrypoint
#
# `.github/workflows/ci.yml` runs each test as `python3 tests/<file>.py` from
# an explicit allowlist (no pytest discovery). Without this block, the file
# would import successfully and exit 0 without running any of the test_*
# functions — silently passing in CI. Mirrors the pattern in
# `tests/test_implement_post_codex_recovery.py`.
# ---------------------------------------------------------------------------


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except Exception as e:
			print(f"  FAIL  {name}: {e}")
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
