"""Upstream clone/fetch/checkout retry in update_workflows.yml's fetch step (issues #11686, #12041)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
UPDATE_WORKFLOWS = REPO_ROOT / ".github" / "workflows" / "update_workflows.yml"

# SEC-001 credential flow: pinned byte for byte so the retry never changes it.
CRED_HELPER_LINE = "UPSTREAM_CRED_HELPER='!f() { test \"$1\" = get || exit 0; echo username=x-access-token; echo \"password=${GH_TOKEN}\"; }; f'"
UPSTREAM_GIT_LINE = 'upstream_git() { git -c credential.helper= -c "credential.helper=${UPSTREAM_CRED_HELPER}" -c core.hooksPath=/dev/null "$@"; }'
FAILED_LINE = 'echo "::error::UPDATE_WORKFLOWS_FETCH outcome=failed stage=$1 attempts=$2"'


def _fetch_step_body() -> str:
	# Text slice rather than a YAML parse so this file runs without PyYAML.
	wf = UPDATE_WORKFLOWS.read_text(encoding="utf-8")
	marker = "\n        id: fetch\n"
	assert wf.count(marker) == 1, "fetch step not found exactly once"
	start = wf.index(marker)
	end = wf.find("\n      - name:", start)
	assert end > start, "fetch step has no following step"
	step = wf[start:end]
	run_marker = "        run: |\n"
	assert step.count(run_marker) == 1
	body = step[step.index(run_marker) + len(run_marker):]
	lines = []
	for line in body.splitlines():
		# The block scalar ends at the first non-empty line indented less
		# than the body (for example the next step's leading comments).
		if line and not line.startswith(" " * 10):
			break
		lines.append(line[10:])
	assert "set -euo pipefail" in lines[0]
	return "\n".join(lines) + "\n"


def test_retry_bound_and_backoff() -> None:
	body = _fetch_step_body()
	assert "UPSTREAM_FETCH_MAX_ATTEMPTS=4\n" in body
	assert "UPSTREAM_FETCH_BACKOFF=(2 4 8)\n" in body
	assert "if upstream_git clone --depth 1 --no-checkout \\\n" in body
	assert 'if upstream_git fetch --force --no-tags --depth 1 origin "${TEMPLATES_REF}"; then break; fi' in body
	assert "UPSTREAM_CHECKOUT_MAX_ATTEMPTS=2\n" in body
	assert 'if upstream_git checkout --detach "${UPSTREAM_SHA}" \\\n' in body
	assert '&& upstream_git sparse-checkout set "${TEMPLATES_DIR}" "${SCRIPTS_DIR}"; then break; fi' in body
	assert 'sleep "${UPSTREAM_FETCH_BACKOFF[0]}"' in body
	assert body.count("checkout --detach") == 1
	assert body.count("sparse-checkout set") == 1
	assert body.count("while :; do") == 3
	# Counters use $((...)) assignment: ((x++)) returns 1 at x=0 under set -e.
	assert "++" not in body


def test_cleanup_targets_only_upstream_tmpdir() -> None:
	body = _fetch_step_body()
	rm_lines = [line.strip() for line in body.splitlines() if re.search(r"(?:^|\s)rm\s", line)]
	assert rm_lines == ['rm -rf "${TMPDIR}/upstream"'], rm_lines
	assert "TMPDIR=$(mktemp -d)\n" in body


def test_outcome_lines_and_reason_code() -> None:
	body = _fetch_step_body()
	assert 'echo "UPDATE_WORKFLOWS_FETCH outcome=ok clone_attempts=${upstream_clone_attempts} fetch_attempts=${upstream_fetch_attempts} checkout_attempts=${upstream_checkout_attempts}"' in body
	assert FAILED_LINE in body
	assert 'echo "failure_reason_code=fetch_$1" >> "$GITHUB_OUTPUT"' in body
	for stage in ("clone", "fetch", "checkout"):
		assert f'upstream_fetch_fail {stage} "${{upstream_{stage}_attempts}}"' in body
	assert "${GH_TOKEN}" not in FAILED_LINE and "https://" not in FAILED_LINE
	# The ok line follows every fallible operation of the step.
	ok_at = body.index('echo "UPDATE_WORKFLOWS_FETCH outcome=ok')
	assert ok_at > body.index("sparse-checkout set")
	assert ok_at > body.index("not a 40-character commit SHA")


def test_credential_helper_and_ref_unchanged() -> None:
	body = _fetch_step_body()
	assert CRED_HELPER_LINE + "\n" in body
	assert UPSTREAM_GIT_LINE + "\n" in body
	assert 'TEMPLATES_REF="refs/tags/stable"\n' in body
	assert "@github.com" not in body
	assert "UPSTREAM_SHA=\"$(git rev-parse 'FETCH_HEAD^{commit}')\"" in body
	assert 'echo "upstream_dir=${TMPDIR}/upstream/${TEMPLATES_DIR}" >> "$GITHUB_OUTPUT"' in body
	assert 'echo "upstream_sha=${UPSTREAM_SHA}" >> "$GITHUB_OUTPUT"' in body


GIT_STUB = r"""#!/usr/bin/env bash
while [ "${1:-}" = "-c" ]; do shift 2; done
sub="${1:-}"
echo "${sub}" >> "${GIT_STUB_STATE}/calls.log"
should_fail() {
  local f="${GIT_STUB_STATE}/$1" n
  n="$(cat "$f" 2>/dev/null || echo "$2")"
  if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$f"; return 0; fi
  echo 0 > "$f"
  return 1
}
leak() { echo "fatal: unable to access 'https://x-access-token:SECRETTOKEN@github.com/o/r.git/'" >&2; }
case "$sub" in
  clone)
    dest="${!#}"
    if [ -d "$dest" ] && [ -n "$(ls -A "$dest")" ]; then
      echo "fatal: destination path '$dest' already exists and is not an empty directory." >&2
      exit 128
    fi
    mkdir -p "$dest"
    touch "$dest/.partial"
    if should_fail clone "${GIT_STUB_CLONE_FAILS:-0}"; then leak; exit 128; fi
    mkdir -p "$dest/.git"
    ;;
  fetch)
    if should_fail fetch "${GIT_STUB_FETCH_FAILS:-0}"; then leak; exit 128; fi
    ;;
  rev-parse)
    echo "ABCDEF0123456789abcdef0123456789abcdef01"
    ;;
  checkout)
    if should_fail checkout "${GIT_STUB_CHECKOUT_FAILS:-0}"; then leak; exit 1; fi
    ;;
  sparse-checkout)
    if should_fail sparse "${GIT_STUB_SPARSE_FAILS:-0}"; then leak; exit 1; fi
    ;;
  *) echo "unexpected git $sub" >&2; exit 2 ;;
esac
exit 0
"""

SLEEP_STUB = """#!/usr/bin/env bash
echo "$1" >> "${SLEEP_LOG}"
"""


def _run(tmp_path: Path, **stub_env: str):
	stubs = tmp_path / "bin"
	stubs.mkdir()
	(stubs / "git").write_text(GIT_STUB, encoding="utf-8")
	(stubs / "sleep").write_text(SLEEP_STUB, encoding="utf-8")
	for stub in stubs.iterdir():
		stub.chmod(0o755)
	state = tmp_path / "state"
	state.mkdir()
	work = tmp_path / "work"
	work.mkdir()
	scratch = tmp_path / "scratch"
	scratch.mkdir()
	gh_output = tmp_path / "github_output"
	gh_output.write_text("", encoding="utf-8")
	script = tmp_path / "fetch.sh"
	script.write_text(_fetch_step_body(), encoding="utf-8")
	env = dict(os.environ)
	env.update(
		{
			"PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
			"TMPDIR": str(scratch),
			"GIT_STUB_STATE": str(state),
			"SLEEP_LOG": str(tmp_path / "sleep.log"),
			"GITHUB_OUTPUT": str(gh_output),
			"GH_TOKEN": "SECRETTOKEN",
			"EVENT_NAME": "workflow_dispatch",
			"DISPATCH_SHA": "",
			**stub_env,
		}
	)
	result = subprocess.run(["bash", str(script)], cwd=work, env=env, capture_output=True, text=True, timeout=60)
	sleep_log = tmp_path / "sleep.log"
	sleeps = sleep_log.read_text(encoding="utf-8").split() if sleep_log.exists() else []
	return result, sleeps, gh_output.read_text(encoding="utf-8")


needs_tools = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("git") is None, reason="needs bash and git")

OK_CASES = {
	"all_succeed": ({}, "clone_attempts=1 fetch_attempts=1 checkout_attempts=1", []),
	"clone_fails_twice": ({"GIT_STUB_CLONE_FAILS": "2"}, "clone_attempts=3 fetch_attempts=1 checkout_attempts=1", ["2", "4"]),
	"fetch_fails_three_times": ({"GIT_STUB_FETCH_FAILS": "3"}, "clone_attempts=1 fetch_attempts=4 checkout_attempts=1", ["2", "4", "8"]),
	# Issue #12041: the partial-clone checkout downloads blobs; one drop retries.
	"checkout_fails_once": ({"GIT_STUB_CHECKOUT_FAILS": "1"}, "clone_attempts=1 fetch_attempts=1 checkout_attempts=2", ["2"]),
	"sparse_checkout_fails_once": ({"GIT_STUB_SPARSE_FAILS": "1"}, "clone_attempts=1 fetch_attempts=1 checkout_attempts=2", ["2"]),
}

FAIL_CASES = {
	"clone_exhausted": ({"GIT_STUB_CLONE_FAILS": "9"}, "clone", 4, ["2", "4", "8"]),
	"fetch_exhausted": ({"GIT_STUB_FETCH_FAILS": "9"}, "fetch", 4, ["2", "4", "8"]),
	"checkout_fails": ({"GIT_STUB_CHECKOUT_FAILS": "9"}, "checkout", 2, ["2"]),
	"sparse_checkout_fails": ({"GIT_STUB_SPARSE_FAILS": "9"}, "checkout", 2, ["2"]),
}


@needs_tools
@pytest.mark.parametrize("case", sorted(OK_CASES))
def test_fetch_step_recovers(tmp_path, case):
	stub_env, counts, expected_sleeps = OK_CASES[case]
	result, sleeps, outputs = _run(tmp_path, **stub_env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"UPDATE_WORKFLOWS_FETCH outcome=ok {counts}\n" in result.stdout
	assert sleeps == expected_sleeps
	assert "upstream_sha=abcdef0123456789abcdef0123456789abcdef01\n" in outputs
	assert "upstream_dir=" in outputs
	assert "failure_reason_code=" not in outputs


@needs_tools
@pytest.mark.parametrize("case", sorted(FAIL_CASES))
def test_fetch_step_fails_closed(tmp_path, case):
	stub_env, stage, attempts, expected_sleeps = FAIL_CASES[case]
	result, sleeps, outputs = _run(tmp_path, **stub_env)
	assert result.returncode == 1, result.stdout + result.stderr
	error_lines = [line for line in result.stdout.splitlines() if "UPDATE_WORKFLOWS_FETCH" in line]
	assert error_lines == [f"::error::UPDATE_WORKFLOWS_FETCH outcome=failed stage={stage} attempts={attempts}"]
	assert "SECRETTOKEN" not in result.stdout
	assert "https://" not in result.stdout
	assert f"failure_reason_code=fetch_{stage}\n" in outputs
	assert "upstream_dir=" not in outputs
	assert "upstream_sha=" not in outputs
	assert sleeps == expected_sleeps
