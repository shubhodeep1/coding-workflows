#!/usr/bin/env python3
"""Issue #12861: the "Resolve integration ref" step retries a dropped connection.

AI Plan run 53169111831 failed with reason=pin_failed because one TLS
handshake to github.com dropped while the step fetched the pinned resolver
ref; a sibling run started in the same minute passed. The primary clone, the
pinned-ref fetch and the fallback clone now go through resolver_git_attempts:
up to 3 tries of the same command, 5 s then 15 s apart, each bounded by
``timeout 60``. A different ref is never tried because of a network failure,
and the outcome after the last try is unchanged.

Each case runs the step's ``run:`` body from all five workflows with a stub
``git`` and a stub ``sleep`` on PATH.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tests"))

from test_workflow_checkout_integration_ref_audit import (  # noqa: E402
	REQUIRED_RESOLVER_WORKFLOWS,
	_FAKE_GH,
	_refctx_run_body,
	_refctx_step,
	_workflow_text,
)


WORKFLOWS = sorted(REQUIRED_RESOLVER_WORKFLOWS)
PIN = "c" * 40
OTHER_SHA = "d" * 40
FAKE_TOKEN = "ghp_FAKESECRET12861stageRetryToken"
FAKE_HEADER = base64.b64encode(f"x-access-token:{FAKE_TOKEN}".encode()).decode()
RETRY_LINE_RE = re.compile(r"^INTEGRATION_REF_RESOLVE_RETRY op=(clone_primary|fetch_ref|clone_fallback) attempt=[23] exit=\d+$")

# Stub git. STUB_CLONE_FAIL_PRIMARY=<n>: the primary clone fails n times and
# leaves a partial (non-empty) target directory. STUB_FETCH_FAIL=<n|always>.
# STUB_HEAD: what `rev-parse HEAD` prints. Like real git, a clone into a
# non-empty directory is refused. Each call is logged as "<sub> <last arg>".
_STUB_GIT = r"""#!/usr/bin/env bash
args=("$@")
sub=""
i=0
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    -c|-C) i=$((i + 2)); continue ;;
    clone|fetch|checkout|rev-parse) sub="${args[$i]}"; break ;;
  esac
  i=$((i + 1))
done
last="${args[${#args[@]}-1]}"
echo "${sub} ${last}" >> "$STUB_GIT_CALLS"
count_file() { echo "$STUB_STATE_DIR/$1"; }
bump() {
  local f n
  f="$(count_file "$1")"
  n="$(cat "$f" 2>/dev/null || echo 0)"
  echo "$((n + 1))" > "$f"
  echo "$n"
}
case "$sub" in
  clone)
    dest="$last"
    if [ -d "$dest" ] && [ -n "$(ls -A "$dest" 2>/dev/null)" ]; then
      echo "fatal: destination path '$dest' already exists and is not an empty directory." >&2
      exit 128
    fi
    case "$dest" in
      */primary)
        n="$(bump clone_primary)"
        if [ "$n" -lt "${STUB_CLONE_FAIL_PRIMARY:-0}" ]; then
          mkdir -p "$dest/.git"
          echo partial > "$dest/.git/partial"
          echo "fatal: unable to access 'https://github.com/shubhodeep1/coding-workflows/': GnuTLS, handshake failed: The TLS connection was non-properly terminated." >&2
          exit 128
        fi ;;
    esac
    mkdir -p "$dest/scripts"
    cat > "$dest/scripts/resolve_integration_ref.sh" <<'STUB'
#!/usr/bin/env bash
echo STUB_RESOLVER_RAN >&2
exit 0
STUB
    exit 0 ;;
  fetch)
    n="$(bump fetch)"
    if [ "${STUB_FETCH_FAIL:-0}" = always ] || [ "$n" -lt "${STUB_FETCH_FAIL:-0}" ]; then
      echo "fatal: unable to access 'https://github.com/shubhodeep1/coding-workflows/': GnuTLS, handshake failed: The TLS connection was non-properly terminated." >&2
      exit 1
    fi
    exit 0 ;;
  rev-parse) echo "${STUB_HEAD:-}"; exit 0 ;;
esac
exit 0
"""

_STUB_SLEEP = """#!/bin/sh
echo "$1" >> "$STUB_SLEEP_LOG"
exit 0
"""


def _run(workflow_name: str, **stub_env: str) -> dict[str, object]:
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		bin_dir = tmp_path / "bin"
		bin_dir.mkdir()
		for name, text in (("git", _STUB_GIT), ("sleep", _STUB_SLEEP), ("gh", _FAKE_GH)):
			path = bin_dir / name
			path.write_text(text, encoding="utf-8")
			path.chmod(0o755)
		state_dir = tmp_path / "state"
		state_dir.mkdir()
		gh_dir = tmp_path / "gh_calls"
		gh_dir.mkdir()
		output = tmp_path / "github_output"
		output.write_text("", encoding="utf-8")
		github_env = tmp_path / "github_env"
		github_env.write_text("", encoding="utf-8")
		calls = tmp_path / "git_calls"
		calls.write_text("", encoding="utf-8")
		sleeps = tmp_path / "sleeps"
		sleeps.write_text("", encoding="utf-8")
		runner_temp = tmp_path / "runner_temp"
		runner_temp.mkdir()
		env = {
			"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
			"ISSUE_NUMBER": "5",
			"TRACKING_ISSUE": "5",
			"RUNNER_TEMP": str(runner_temp),
			"GITHUB_OUTPUT": str(output),
			"GITHUB_ENV": str(github_env),
			"GITHUB_RUN_ID": "1",
			"GITHUB_RUN_ATTEMPT": "1",
			"GH_TOKEN": FAKE_TOKEN,
			"GITHUB_REPOSITORY": "consumer/repo",
			"GITHUB_SHA": "a" * 40,
			"RETARGET_DEFAULT_BRANCH": "main",
			"CI_TRIAGE_PR_BRANCH_ROUTING_ENABLED": "true",
			"SUPPORT_REF_WORKFLOW_JOB_JSON": (
				'{"workflow_ref":"shubhodeep1/coding-workflows/.github/workflows/%s@%s"}' % (workflow_name, PIN)
			),
			"STUB_GIT_CALLS": str(calls),
			"STUB_STATE_DIR": str(state_dir),
			"STUB_SLEEP_LOG": str(sleeps),
			"FAKE_GH_DIR": str(gh_dir),
		}
		env.update(stub_env)
		res = subprocess.run(
			["bash", "-c", _refctx_run_body(workflow_name)],
			env=env, capture_output=True, text=True, timeout=120,
		)
		out = res.stdout + res.stderr
		return {
			"rc": res.returncode,
			"out": out,
			"gh_output": output.read_text(encoding="utf-8"),
			"calls": calls.read_text(encoding="utf-8").splitlines(),
			"sleeps": sleeps.read_text(encoding="utf-8").split(),
			"retries": [ln for ln in out.splitlines() if ln.startswith("INTEGRATION_REF_RESOLVE_RETRY")],
		}


def _case_fetch_once(wf: str) -> dict[str, object]:
	return _run(wf, STUB_FETCH_FAIL="1", STUB_HEAD=PIN)


def _case_primary_partial(wf: str) -> dict[str, object]:
	return _run(wf, STUB_CLONE_FAIL_PRIMARY="1", STUB_HEAD=PIN)


def _case_fetch_always(wf: str) -> dict[str, object]:
	return _run(wf, STUB_FETCH_FAIL="always", STUB_HEAD=PIN)


def _case_mismatch(wf: str) -> dict[str, object]:
	return _run(wf, STUB_HEAD=OTHER_SHA)


@pytest.mark.parametrize("workflow_name", WORKFLOWS)
def test_fetch_fails_once_then_pins(workflow_name: str) -> None:
	r = _case_fetch_once(workflow_name)
	assert r["rc"] == 0, r["out"]
	assert "STUB_RESOLVER_RAN" in r["out"], r["out"]
	assert r["retries"] == ["INTEGRATION_REF_RESOLVE_RETRY op=fetch_ref attempt=2 exit=1"], r["out"]
	assert r["sleeps"] == ["5"], r["sleeps"]
	assert "resolver_unavailable" not in r["out"], r["out"]
	fetches = [c for c in r["calls"] if c.startswith("fetch ")]
	assert fetches == [f"fetch {PIN}"] * 2, r["calls"]


@pytest.mark.parametrize("workflow_name", WORKFLOWS)
def test_primary_clone_partial_dir_then_succeeds(workflow_name: str) -> None:
	r = _case_primary_partial(workflow_name)
	assert r["rc"] == 0, r["out"]
	assert "STUB_RESOLVER_RAN" in r["out"], r["out"]
	assert r["retries"] == ["INTEGRATION_REF_RESOLVE_RETRY op=clone_primary attempt=2 exit=128"], r["out"]
	assert r["sleeps"] == ["5"], r["sleeps"]
	clones = [c for c in r["calls"] if c.startswith("clone ")]
	assert len(clones) == 2 and all(c.endswith("/primary") for c in clones), r["calls"]
	assert "already exists and is not an empty directory" not in r["out"], r["out"]


@pytest.mark.parametrize("workflow_name", WORKFLOWS)
def test_fetch_always_fails_refuses_same_ref(workflow_name: str) -> None:
	r = _case_fetch_always(workflow_name)
	assert r["rc"] == 1, r["out"]
	assert "STUB_RESOLVER_RAN" not in r["out"], r["out"]
	assert "ref=" not in r["gh_output"], r["gh_output"]
	assert r["sleeps"] == ["5", "15"], r["sleeps"]
	assert r["retries"] == [
		"INTEGRATION_REF_RESOLVE_RETRY op=fetch_ref attempt=2 exit=1",
		"INTEGRATION_REF_RESOLVE_RETRY op=fetch_ref attempt=3 exit=1",
	], r["out"]
	assert "INTEGRATION_REF_RESOLVE outcome=resolver_unavailable reason=pin_failed" in r["out"], r["out"]
	assert f"pinned_ref={PIN}" in r["out"], r["out"]
	fetches = [c for c in r["calls"] if c.startswith("fetch ")]
	assert fetches == [f"fetch {PIN}"] * 3, r["calls"]
	assert not any(c.endswith("/fallback") for c in r["calls"]), r["calls"]


@pytest.mark.parametrize("workflow_name", WORKFLOWS)
def test_pinned_commit_mismatch_refused_without_retry(workflow_name: str) -> None:
	r = _case_mismatch(workflow_name)
	assert r["rc"] == 1, r["out"]
	assert "INTEGRATION_REF_RESOLVE outcome=resolver_unavailable reason=pin_failed" in r["out"], r["out"]
	assert "STUB_RESOLVER_RAN" not in r["out"], r["out"]
	assert r["retries"] == [] and r["sleeps"] == [], r["out"]
	fetches = [c for c in r["calls"] if c.startswith("fetch ")]
	assert fetches == [f"fetch {PIN}"], r["calls"]


@pytest.mark.parametrize("workflow_name", WORKFLOWS)
def test_no_credential_in_output(workflow_name: str) -> None:
	for case in (_case_fetch_once, _case_primary_partial, _case_fetch_always, _case_mismatch):
		r = case(workflow_name)
		label = f"{workflow_name} {case.__name__}"
		assert FAKE_TOKEN not in r["out"], label
		assert FAKE_HEADER not in r["out"], label
		for line in r["retries"]:
			assert RETRY_LINE_RE.match(line), f"{label}: {line!r}"


def _retry_function_text(workflow_name: str) -> str:
	step = _refctx_step(_workflow_text(workflow_name))
	start = step.index("resolver_git() {")
	attempts = step.index("resolver_git_attempts() {", start)
	end = step.index("\n          }\n", attempts) + len("\n          }\n")
	return step[start:end]


def test_retry_function_text_identical() -> None:
	texts = {wf: _retry_function_text(wf) for wf in WORKFLOWS}
	reference = texts[WORKFLOWS[0]]
	for wf, text in texts.items():
		assert text == reference, f"{wf} resolver_git / resolver_git_attempts text differs from {WORKFLOWS[0]}"
	for wf in WORKFLOWS:
		step = _refctx_step(_workflow_text(wf))
		assert "timeout 60 git -c" in step, wf
		assert "resolver_git_attempts clone_primary " in step, wf
		assert "resolver_git_attempts fetch_ref - -C " in step, wf
		assert "resolver_git_attempts clone_fallback " in step, wf
		assert "resolver_git clone" not in step and "resolver_git -C" not in step, wf
