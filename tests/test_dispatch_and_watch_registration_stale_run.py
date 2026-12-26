#!/usr/bin/env python3
"""The dispatch watcher never watches a run created before its own dispatch (#11765).

Release gate run 51100997092 (orphan-workflows-test, step "Dispatch & watch -
validation-refresh"): `gh workflow run` printed the new run 51232199594, but
scripts/dispatch_and_watch_workflow_run.sh picked the older run 51108565251
from the runs list, read `completed`/`failure` on its first poll and failed
the gate. #11766 made the watcher use the run id gh prints. When gh prints no
run URL, the list lookup now also requires the listed run's created_at to be
at or after the dispatch window start minus a 30 s clock-skew allowance, on
both the pre-dispatch-snapshot path and the fallback `created=>` path; an
older run yields no id and the watcher keeps polling until the registration
deadline.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = ("dispatch_and_watch_workflow_run.sh", "comprehensive_test_and_release_gh_api.sh")

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the watcher")

# Run 100: an earlier attempt's child, created well before the dispatch and
# already completed with failure. Run 200: this dispatch's child, created "now"
# on the stub's clock.
GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "${STUB_GH_LOG}"
if [ "${1:-}" = "workflow" ]; then
	[ -z "${STUB_DISPATCH_STDOUT:-}" ] || printf '%s\n' "${STUB_DISPATCH_STDOUT}"
	exit 0
fi
shift
jq_expr=""
path=""
while [ "$#" -gt 0 ]; do
	case "$1" in
		--jq) jq_expr="$2"; shift 2 ;;
		-X) shift 2 ;;
		*) path="$1"; shift ;;
	esac
done
# Created a day before "now" on the stub clock, so it is always pre-dispatch.
old_created="$(date -u -d "@$(( $(date +%s) - 86400 ))" +%Y-%m-%dT%H:%M:%SZ)"
old_run="{\"id\":100,\"created_at\":\"${old_created}\",\"status\":\"completed\",\"conclusion\":\"failure\"}"
case "${path}" in
	*"/runs?event=workflow_dispatch&per_page=1")
		if [ "${STUB_PRE_LOOKUP_OK:-1}" = "1" ]; then
			body='{"workflow_runs":[{"id":50,"created_at":"2026-11-01T00:00:00Z"}]}'
		else
			# A non-numeric id forces the fallback path without backoff sleeps.
			body='{"workflow_runs":[{"id":"not-a-number"}]}'
		fi ;;
	*"/runs?event=workflow_dispatch&"*)
		n="$(cat "${STUB_LIST_COUNT}" 2>/dev/null || echo 0)"
		n=$((n + 1))
		echo "${n}" > "${STUB_LIST_COUNT}"
		if [ "${n}" -le "${STUB_OLD_ONLY_LISTS:-0}" ]; then
			body="{\"workflow_runs\":[${old_run}]}"
		else
			now="$(date -u -d "@$(date +%s)" +%Y-%m-%dT%H:%M:%SZ)"
			body="{\"workflow_runs\":[${old_run},{\"id\":200,\"created_at\":\"${now}\",\"status\":\"in_progress\",\"conclusion\":null}]}"
		fi ;;
	*"/actions/runs/100") body='{"status":"completed","conclusion":"failure"}' ;;
	*"/actions/runs/200") body='{"status":"completed","conclusion":"success"}' ;;
	*) exit 1 ;;
esac
if [ -n "${jq_expr}" ]; then
	printf '%s' "${body}" | jq -r "${jq_expr}"
else
	printf '%s\n' "${body}"
fi
"""

# Fake clock: every stubbed sleep advances `date +%s`, so the registration
# deadline is reached without real waiting.
SLEEP_STUB = """#!/usr/bin/env bash
echo "$1" >> "${STUB_SLEEP_LOG}"
off="$(cat "${STUB_CLOCK_OFFSET}" 2>/dev/null || echo 0)"
echo "$(( off + $1 ))" > "${STUB_CLOCK_OFFSET}"
"""

DATE_STUB = """#!/usr/bin/env bash
if [ "$#" -eq 1 ] && [ "$1" = "+%s" ]; then
	off="$(cat "${STUB_CLOCK_OFFSET}" 2>/dev/null || echo 0)"
	echo "$(( $("${STUB_REAL_DATE}" +%s) + off ))"
	exit 0
fi
exec "${STUB_REAL_DATE}" "$@"
"""


def _run(
	*,
	pre_lookup_ok: bool,
	old_only_lists: int,
	dispatch_stdout: str = "",
	registration_timeout: int = 600,
) -> tuple[int, str, list[str], list[int]]:
	bash = shutil.which("bash")
	real_date = shutil.which("date")
	assert bash is not None and real_date is not None
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		(tmp / "scripts").mkdir()
		for helper in HELPERS:
			shutil.copyfile(REPO_ROOT / "scripts" / helper, tmp / "scripts" / helper)
		bindir = tmp / "bin"
		bindir.mkdir()
		for name, body in (("gh", GH_STUB), ("sleep", SLEEP_STUB), ("date", DATE_STUB)):
			stub = bindir / name
			stub.write_text(body, encoding="utf-8")
			stub.chmod(0o755)
		gh_log = tmp / "gh.log"
		gh_log.write_text("", encoding="utf-8")
		sleep_log = tmp / "sleep.log"
		sleep_log.write_text("", encoding="utf-8")
		clock = tmp / "clock_offset"
		clock.write_text("0", encoding="utf-8")
		output = tmp / "github_output"
		output.write_text("", encoding="utf-8")
		env = {
			"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
			"HOME": str(tmp),
			"GITHUB_OUTPUT": str(output),
			"STUB_GH_LOG": str(gh_log),
			"STUB_SLEEP_LOG": str(sleep_log),
			"STUB_CLOCK_OFFSET": str(clock),
			"STUB_REAL_DATE": real_date,
			"STUB_LIST_COUNT": str(tmp / "list_count"),
			"STUB_PRE_LOOKUP_OK": "1" if pre_lookup_ok else "0",
			"STUB_OLD_ONLY_LISTS": str(old_only_lists),
		}
		if dispatch_stdout:
			env["STUB_DISPATCH_STDOUT"] = dispatch_stdout
		proc = subprocess.run(
			[
				bash,
				"scripts/dispatch_and_watch_workflow_run.sh",
				"--repo", "owner/repo",
				"--workflow", "validation-refresh.yml",
				"--display-name", "validation-refresh",
				"--registration-timeout-secs", str(registration_timeout),
				"--registration-poll-interval-secs", "5",
				"--completion-timeout-secs", "600",
				"--completion-poll-interval-secs", "15",
			],
			cwd=tmp,
			env=env,
			capture_output=True,
			text=True,
			check=False,
			timeout=120,
		)
		calls = [line for line in gh_log.read_text(encoding="utf-8").splitlines() if line]
		sleeps = [int(line) for line in sleep_log.read_text(encoding="utf-8").splitlines() if line.strip()]
	return proc.returncode, proc.stdout + proc.stderr, calls, sleeps


def _list_calls(calls: list[str]) -> list[str]:
	"""The registration list reads (the pre-dispatch lookup uses per_page=1)."""
	return [c for c in calls if "/runs?event=workflow_dispatch&" in c and "per_page=10" in c]


def _read_old_run(calls: list[str]) -> bool:
	"""True when any gh call read run 100 itself (status, jobs or cancel)."""
	return any(
		part.endswith("/actions/runs/100") or "/actions/runs/100/" in part
		for c in calls for part in c.split()
	)


@pytest.mark.parametrize("pre_lookup_ok", [True, False], ids=["snapshot_ok", "snapshot_failed"])
def test_older_completed_run_is_skipped_until_the_new_run_lists(pre_lookup_ok: bool) -> None:
	rc, out, calls, sleeps = _run(pre_lookup_ok=pre_lookup_ok, old_only_lists=2)
	assert rc == 0, out
	assert "Watching run #200" in out, out
	assert "Watching run #100" not in out, out
	assert not _read_old_run(calls), calls
	assert len(_list_calls(calls)) == 3, calls
	assert sleeps.count(5) >= 2, sleeps
	if not pre_lookup_ok:
		assert any("&created=>" in c for c in _list_calls(calls)), calls


def test_only_an_older_run_listed_ends_as_not_registered() -> None:
	rc, out, calls, _sleeps = _run(pre_lookup_ok=True, old_only_lists=10_000, registration_timeout=30)
	assert rc == 1, out
	assert "::error::validation-refresh dispatch did not register" in out, out
	assert "Watching run #" not in out, out
	assert not _read_old_run(calls), calls
	assert len(_list_calls(calls)) >= 2, calls


@pytest.mark.parametrize("pre_lookup_ok", [True, False], ids=["snapshot_ok", "snapshot_failed"])
def test_run_url_from_gh_is_watched_when_the_pre_dispatch_lookup_fails(pre_lookup_ok: bool) -> None:
	"""Case (a) of #11765: a printed run URL wins whatever the snapshot state."""
	rc, out, calls, _sleeps = _run(
		pre_lookup_ok=pre_lookup_ok,
		old_only_lists=10_000,
		dispatch_stdout="https://github.com/owner/repo/actions/runs/200",
	)
	assert rc == 0, out
	assert "Watching run #200" in out, out
	assert _list_calls(calls) == [], calls
	assert not _read_old_run(calls), calls
