"""One retry for transient partial-clone (blob:none) checkouts (issue #12041).

actions/checkout retries its git fetch but not the git checkout that downloads
the file contents of a `filter: blob:none` clone, and the raw-git partial
clones in update_workflows.yml and workflow_integrity.yml ran their checkout
once. Each now gets exactly one retry; a permanent failure still fails.
Text slices only, so this file runs without PyYAML.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
REVIEW_AUTOFIX = WORKFLOWS / "review_autofix.yml"
UPDATE_WORKFLOWS = WORKFLOWS / "update_workflows.yml"
WORKFLOW_INTEGRITY = WORKFLOWS / "workflow_integrity.yml"

STEP_RE = re.compile(r"^(?P<indent> *)- ", re.MULTILINE)


def _steps(text: str) -> list[str]:
	# Every YAML list item (step) as its own text block, in file order.
	blocks = []
	lines = text.splitlines(keepends=True)
	for index, line in enumerate(lines):
		match = STEP_RE.match(line)
		if not match:
			continue
		indent = len(match["indent"])
		block = [line]
		for follower in lines[index + 1:]:
			stripped = follower.strip()
			if stripped and (len(follower) - len(follower.lstrip(" "))) <= indent:
				break
			block.append(follower)
		blocks.append("".join(block))
	return blocks


def _codex_agent_steps() -> list[str]:
	text = REVIEW_AUTOFIX.read_text(encoding="utf-8")
	job = text.split("\n  codex-agent:\n", 1)[1]
	job = re.split(r"\n  [A-Za-z0-9_-]+:\n", job, maxsplit=1)[0]
	return [block for block in _steps(job) if block.startswith("      - ")]


def _step_named(steps: list[str], name: str) -> int:
	matches = [index for index, block in enumerate(steps) if block.startswith(f"      - name: {name}\n")]
	assert len(matches) == 1, (name, matches)
	return matches[0]


def _with_lines(block: str) -> list[str]:
	# The `with:` key/value lines without comments.
	body = block.split("\n        with:\n", 1)[1]
	out = []
	for line in body.splitlines():
		if line.strip() and not line.startswith("          "):
			break
		stripped = line.strip()
		if stripped and not stripped.startswith("#"):
			out.append(stripped)
	return out


def _key(block: str, key: str) -> str | None:
	match = re.search(rf"^        {re.escape(key)}: (.*)$", block, re.MULTILINE)
	return match[1] if match else None


def test_review_checkout_has_one_retry_step() -> None:
	steps = _codex_agent_steps()
	first_at = _step_named(steps, "Checkout repo")
	first = steps[first_at]
	assert _key(first, "id") == "checkout_repo"
	assert _key(first, "continue-on-error") == "true"
	retry = steps[first_at + 1]
	assert retry.startswith("      - name: Retry checkout repo\n")
	assert _key(retry, "if") == "${{ steps.checkout_repo.outcome == 'failure' }}"
	assert _key(retry, "continue-on-error") is None
	assert _key(retry, "uses") == _key(first, "uses")
	assert (_key(first, "uses") or "").startswith("actions/checkout@")
	assert first_at + 1 < _step_named(steps, "Reject project OpenCode configuration before agent setup")
	assert sum(1 for block in steps if block.startswith("      - name: Retry checkout repo\n")) == 1


def test_retry_step_repeats_the_first_checkout_inputs() -> None:
	steps = _codex_agent_steps()
	first_at = _step_named(steps, "Checkout repo")
	first_with = _with_lines(steps[first_at])
	assert _with_lines(steps[first_at + 1]) == first_with
	assert "persist-credentials: false" in first_with
	assert "filter: blob:none" in first_with
	assert "token: ${{ secrets.GH_PAT }}" in first_with


def test_every_blob_none_actions_checkout_has_a_retry() -> None:
	found = 0
	for path in sorted(WORKFLOWS.glob("*.yml")):
		steps = _steps(path.read_text(encoding="utf-8"))
		for index, block in enumerate(steps):
			if "uses: actions/checkout@" not in block or not re.search(r"^\s+filter: blob:none\s*$", block, re.MULTILINE):
				continue
			if re.search(r"^\s+if: \$\{\{ steps\.[A-Za-z0-9_]+\.outcome == 'failure' \}\}$", block, re.MULTILINE):
				continue  # this is the retry itself
			found += 1
			step_id = re.search(r"^\s+id: ([A-Za-z0-9_-]+)$", block, re.MULTILINE)
			assert step_id, (path.name, block[:80])
			assert re.search(r"^\s+continue-on-error: true$", block, re.MULTILINE), (path.name, step_id[1])
			assert index + 1 < len(steps), (path.name, step_id[1])
			retry = steps[index + 1]
			assert "uses: actions/checkout@" in retry, (path.name, step_id[1])
			assert f"if: ${{{{ steps.{step_id[1]}.outcome == 'failure' }}}}" in retry, (path.name, step_id[1])
			assert "continue-on-error" not in retry, (path.name, step_id[1])
	assert found >= 1


def _review_job_steps(job_name: str) -> list[str]:
	text = REVIEW_AUTOFIX.read_text(encoding="utf-8")
	job = text.split(f"\n  {job_name}:\n", 1)[1]
	job = re.split(r"\n  [A-Za-z0-9_-]+:\n", job, maxsplit=1)[0]
	return [block for block in _steps(job) if block.startswith("      - ")]


def test_fingerprint_cap_support_checkout_has_one_retry_step() -> None:
	# The sparse support-source checkout (no filter:, so blob:none) of the
	# fingerprint-cap-block job gets the same single retry (#12041).
	steps = _review_job_steps("fingerprint-cap-block")
	first_at = _step_named(steps, "Checkout workflow support source")
	first = steps[first_at]
	assert _key(first, "id") == "checkout_cap_support"
	assert _key(first, "continue-on-error") == "true"
	retry = steps[first_at + 1]
	assert retry.startswith("      - name: Retry workflow support source checkout\n")
	assert _key(retry, "if") == "${{ steps.checkout_cap_support.outcome == 'failure' }}"
	assert _key(retry, "continue-on-error") is None
	assert _key(retry, "uses") == _key(first, "uses")
	assert _with_lines(retry) == _with_lines(first)
	assert first_at + 1 < _step_named(steps, "Verify workflow support source")


def test_every_review_sparse_checkout_fails_open_or_retries() -> None:
	# actions/checkout fetches a sparse checkout without filter: as blob:none.
	# In review_autofix.yml each such step either fails open
	# (continue-on-error, possibly followed by its retry) or is the retry.
	found = 0
	for block in _steps(REVIEW_AUTOFIX.read_text(encoding="utf-8")):
		if "uses: actions/checkout@" not in block or not re.search(r"^\s+sparse-checkout: ", block, re.MULTILINE):
			continue
		if re.search(r"^\s+filter: ", block, re.MULTILINE):
			continue
		found += 1
		is_retry = re.search(r"^\s+if: \$\{\{ steps\.[A-Za-z0-9_]+\.outcome == 'failure' \}\}$", block, re.MULTILINE)
		fails_open = re.search(r"^\s+continue-on-error: true$", block, re.MULTILINE)
		assert is_retry or fails_open, block[:120]
	assert found >= 1


def _verify_job_run() -> str:
	text = UPDATE_WORKFLOWS.read_text(encoding="utf-8")
	start = text.index('rgit clone --quiet --depth 1 --no-checkout --filter=blob:none --sparse "${RELEASE_URL}"')
	return text[start:text.index("release_sha_mismatch", text.index("sparse-checkout set workflow-templates scripts", start))]


def test_update_workflows_verify_retries_checkout_once() -> None:
	segment = _verify_job_run()
	loop = segment[segment.index("for verify_checkout_attempt in 1 2; do"):segment.index("          done\n")]
	assert 'rgit -C "${RELEASE_ROOT}" checkout --quiet --detach "${UPSTREAM_SHA}"' in loop
	assert 'rgit -C "${RELEASE_ROOT}" sparse-checkout set workflow-templates scripts; then break; fi' in loop
	assert '[ "${verify_checkout_attempt}" -lt 2 ] || reject release release_clone_failed' in loop
	assert "sleep 5" in loop
	assert segment.count("checkout --quiet --detach") == 1


def _integrity_fetch_body() -> str:
	wf = WORKFLOW_INTEGRITY.read_text(encoding="utf-8")
	marker = "\n        id: fetch\n"
	assert wf.count(marker) == 1
	start = wf.index(marker)
	step = wf[start:wf.find("\n      - name:", start)]
	run_marker = "        run: |\n"
	assert step.count(run_marker) == 1
	lines = []
	for line in step[step.index(run_marker) + len(run_marker):].splitlines():
		if line and not line.startswith(" " * 10):
			break
		lines.append(line[10:])
	assert lines[0] == "set -euo pipefail"
	return "\n".join(lines) + "\n"


GIT_STUB = r"""#!/usr/bin/env bash
while :; do
  case "${1:-}" in
    -c|-C) shift 2 ;;
    *) break ;;
  esac
done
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
  clone) mkdir -p "${!#}/.git" ;;
  config|fetch) ;;
  checkout) if should_fail checkout "${GIT_STUB_CHECKOUT_FAILS:-0}"; then leak; exit 1; fi ;;
  sparse-checkout) if should_fail sparse "${GIT_STUB_SPARSE_FAILS:-0}"; then leak; exit 1; fi ;;
  *) echo "unexpected git $sub" >&2; exit 2 ;;
esac
exit 0
"""

SLEEP_STUB = """#!/usr/bin/env bash
echo "$1" >> "${SLEEP_LOG}"
"""


def _run_integrity_fetch(tmp_path: Path, **stub_env: str):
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
	gh_output = tmp_path / "github_output"
	gh_output.write_text("", encoding="utf-8")
	script = tmp_path / "fetch.sh"
	script.write_text(_integrity_fetch_body(), encoding="utf-8")
	env = dict(os.environ)
	env.update({
		"PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
		"GIT_STUB_STATE": str(state),
		"SLEEP_LOG": str(tmp_path / "sleep.log"),
		"GITHUB_OUTPUT": str(gh_output),
		"GH_TOKEN": "SECRETTOKEN",
		"WORK": str(work),
		"RELEASE_SHA": "a" * 40,
		"INTEGRITY_UPSTREAM_REPO": "shubhodeep1/coding-workflows",
		**stub_env,
	})
	result = subprocess.run(["bash", str(script)], cwd=work, env=env, capture_output=True, text=True, timeout=60)
	sleep_log = tmp_path / "sleep.log"
	sleeps = sleep_log.read_text(encoding="utf-8").split() if sleep_log.exists() else []
	return result, sleeps, gh_output.read_text(encoding="utf-8")


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@needs_bash
@pytest.mark.parametrize("stub_env", [{}, {"GIT_STUB_CHECKOUT_FAILS": "1"}, {"GIT_STUB_SPARSE_FAILS": "1"}])
def test_workflow_integrity_fetch_recovers(tmp_path, stub_env):
	result, sleeps, outputs = _run_integrity_fetch(tmp_path, **stub_env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "upstream_root=" in outputs
	assert sleeps == (["5"] if stub_env else [])


@needs_bash
@pytest.mark.parametrize("stub_env", [{"GIT_STUB_CHECKOUT_FAILS": "9"}, {"GIT_STUB_SPARSE_FAILS": "9"}])
def test_workflow_integrity_fetch_retries_checkout_once(tmp_path, stub_env):
	result, sleeps, outputs = _run_integrity_fetch(tmp_path, **stub_env)
	assert result.returncode == 1, result.stdout + result.stderr
	lines = [line for line in result.stdout.splitlines() if "WORKFLOW_INTEGRITY" in line]
	assert lines == ["::error::WORKFLOW_INTEGRITY outcome=error reason=release_clone_failed"]
	assert "SECRETTOKEN" not in result.stdout
	assert "upstream_root=" not in outputs
	assert sleeps == ["5"]
