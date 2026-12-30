"""Contract tests for implement.yml "Handle no-op implementation" (#12590).

Covers BUG-001 (labels before a best-effort comment POST), BUG-002 (ancestry
threshold clamp), SEC-002 (only trusted no-op comments count in the ancestor
walk) and EXPR-003 (no inline `${{ }}` expressions in the run body).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expanded_implement_text  # noqa: E402

STEP_NAME = "Handle no-op implementation"
TRUSTED_LOGIN = "pipeline-bot"


def _step_block(step_name: str) -> list[str]:
	lines = expanded_implement_text().splitlines()
	needle = f"- name: {step_name}"
	for idx, line in enumerate(lines):
		if line.strip() != needle:
			continue
		step_indent = len(line) - len(line.lstrip(" "))
		end = len(lines)
		for j in range(idx + 1, len(lines)):
			candidate = lines[j]
			if candidate.strip().startswith("- name:"):
				indent = len(candidate) - len(candidate.lstrip(" "))
				if indent == step_indent:
					end = j
					break
		return lines[idx:end]
	raise AssertionError(f"Step not found in workflow: {step_name}")


def _extract_run_script(step_name: str) -> str:
	block = _step_block(step_name)
	run_idx = -1
	run_indent = 0
	for i, line in enumerate(block):
		if line.strip() == "run: |":
			run_idx = i
			run_indent = len(line) - len(line.lstrip(" "))
			break
	if run_idx == -1:
		raise AssertionError(f"Step has no run block: {step_name}")

	script_lines: list[str] = []
	for line in block[run_idx + 1 :]:
		if line.strip() == "":
			script_lines.append("")
			continue
		indent = len(line) - len(line.lstrip(" "))
		if indent <= run_indent:
			break
		prefix = " " * (run_indent + 2)
		if line.startswith(prefix):
			script_lines.append(line[len(prefix) :])
		else:
			script_lines.append(line.lstrip())
	return "\n".join(script_lines) + "\n"


def _run_body() -> str:
	return _extract_run_script(STEP_NAME)


# --------------------------------------------------------------------------
# Static contract
# --------------------------------------------------------------------------


def test_run_body_has_no_inline_expressions() -> None:
	body = _run_body()
	assert "${{" not in body, "run body must use env vars, not inline ${{ }} expressions"
	assert 'REPO="${GITHUB_REPOSITORY}"' in body
	assert "${GITHUB_RUN_ID}" in body
	assert 'RUN_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"' in body


def test_labels_before_guarded_comment_post() -> None:
	body = _run_body()
	start = body.find("\nnoop_body=")
	assert start != -1, "fall-through noop_body assignment must exist"
	region = body[start:]
	guarded_post = 'if ! gh_retry gh api "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="${noop_body}" >/dev/null; then'
	post_idx = region.find(guarded_post)
	assert post_idx != -1, "the no-op comment POST must be guarded with `if !`"
	label_idx = region.find("--add-label 'ai:implementation-failed'")
	ensure_idx = region.find("ensure_label_exists")
	assert label_idx != -1 and label_idx < post_idx, "label edit must run before the comment POST"
	assert ensure_idx != -1 and ensure_idx < post_idx, "ensure_label_exists must run before the comment POST"
	for line in body.splitlines():
		if '-f body="${noop_body}"' in line:
			assert line.lstrip().startswith("if ! gh_retry gh api"), f"unguarded no-op POST: {line!r}"
	assert "Could not post the no-op comment" in region
	# A persistent label-create failure must not end the step under set -e.
	assert 'ensure_label_exists "ai:implementation-failed" "${REPO}" || true' in region


def test_threshold_clamp() -> None:
	body = _run_body()
	check_idx = body.find('[[ "${threshold}" =~ ^[1-9][0-9]*$ ]] || threshold=2')
	clamp_idx = body.find('echo "IMPL_NOOP_ANCESTRY_THRESHOLD clamped=10"')
	loop_idx = body.find("for hop in")
	assert check_idx != -1 and clamp_idx != -1 and loop_idx != -1
	assert check_idx < clamp_idx < loop_idx
	assert '"${#threshold}" -gt 2' in body, "long digit strings must be clamped without an integer overflow"


def test_marker_and_login_filter() -> None:
	body = _run_body()
	assert "<!-- ai:implement-noop:v1 issue=${ISSUE_NUMBER} -->" in body
	assert "gh api user --jq .login" in body
	assert r"^[A-Za-z0-9][A-Za-z0-9_-]*(\[bot\])?$" in body
	assert '.user.login // \\"\\") == \\"${noop_trusted_login}\\"' in body
	assert "contains(\\\"${noop_v1_marker}\\\")" in body
	# Guard 2 headers keep their order and the step keeps its success-no-op marker.
	assert body.find("Guard 1 (Q2)") < body.find("Guard 2 (Q1)")
	assert "ai:implement-success-noop:v1" in body


# --------------------------------------------------------------------------
# Behaviour (stub gh)
# --------------------------------------------------------------------------

_GH_STUB = r"""#!/usr/bin/env bash
{ printf '%s' "$*" | tr '\n' ' '; printf '\n'; } >> "${STUB_LOG}"
if [ "${1:-}" != "api" ]; then
	exit 0
fi
path="$2"
shift 2
jq_filter=""
is_post=0
while [ $# -gt 0 ]; do
	case "$1" in
		--jq) jq_filter="$2"; shift 2 ;;
		-f) is_post=1; shift 2 ;;
		*) shift ;;
	esac
done
if [ "${is_post}" = 1 ]; then
	[ "${STUB_POST_FAIL:-0}" = 1 ] && exit 1
	echo '{}'
	exit 0
fi
case "${path}" in
	user)
		[ "${STUB_USER_FAIL:-0}" = 1 ] && exit 1
		data="{\"login\":\"${STUB_LOGIN}\"}"
		;;
	repos/o/r/issues/*/comments)
		n="${path#repos/o/r/issues/}"; n="${n%/comments}"
		if [ "${STUB_ENDLESS:-0}" = 1 ]; then
			data="[{\"user\":{\"login\":\"${STUB_LOGIN}\"},\"body\":\"x <!-- ai:implement-noop:v1 issue=${n} -->\"}]"
		elif [ -f "${STUB_DIR}/comments_${n}.json" ]; then
			data="$(cat "${STUB_DIR}/comments_${n}.json")"
		else
			data='[]'
		fi
		;;
	repos/o/r/issues/*)
		n="${path#repos/o/r/issues/}"
		if [ "${STUB_ENDLESS:-0}" = 1 ]; then
			data="{\"body\":\"Re-issued from #$((n + 1))\"}"
		elif [ -f "${STUB_DIR}/issue_${n}.json" ]; then
			data="$(cat "${STUB_DIR}/issue_${n}.json")"
		else
			data='{"body":""}'
		fi
		;;
	*) data='{}' ;;
esac
if [ -n "${jq_filter}" ]; then
	printf '%s' "${data}" | jq -r "${jq_filter}"
else
	printf '%s' "${data}"
fi
"""


def _require_tools() -> None:
	if shutil.which("bash") is None or shutil.which("jq") is None:
		pytest.skip("bash and jq are required for the behaviour tests")


def _run_step(
	*,
	threshold: str = "2",
	issues: dict[int, str] | None = None,
	comments: dict[int, list[dict]] | None = None,
	extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, list[str]]:
	_require_tools()
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		bin_dir = tmp_path / "bin"
		bin_dir.mkdir()
		stub = bin_dir / "gh"
		stub.write_text(_GH_STUB, encoding="utf-8")
		stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
		data_dir = tmp_path / "data"
		data_dir.mkdir()
		for num, issue_body in (issues or {}).items():
			(data_dir / f"issue_{num}.json").write_text(json.dumps({"body": issue_body}), encoding="utf-8")
		for num, items in (comments or {}).items():
			(data_dir / f"comments_{num}.json").write_text(json.dumps(items), encoding="utf-8")
		support_dir = tmp_path / "support"
		support_dir.mkdir()
		log_path = tmp_path / "gh.log"
		log_path.write_text("", encoding="utf-8")
		script_path = tmp_path / "step.sh"
		script_path.write_text(_run_body(), encoding="utf-8")
		env = {
			"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
			"HOME": str(tmp_path),
			"TMPDIR": str(tmp_path),
			"GITHUB_REPOSITORY": "o/r",
			"GITHUB_SERVER_URL": "https://github.example",
			"GITHUB_RUN_ID": "42",
			"ISSUE_NUMBER": "100",
			"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(support_dir),
			"IMPL_NOOP_ANCESTRY_THRESHOLD": threshold,
			"STUB_LOG": str(log_path),
			"STUB_DIR": str(data_dir),
			"STUB_LOGIN": TRUSTED_LOGIN,
		}
		env.update(extra_env or {})
		proc = subprocess.run(
			["bash", str(script_path)],
			cwd=str(tmp_path),
			env=env,
			capture_output=True,
			text=True,
			timeout=60,
		)
		calls = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line]
	return proc, calls


def _index(calls: list[str], predicate) -> int:
	for i, call in enumerate(calls):
		if predicate(call):
			return i
	return -1


def _is_label_edit(call: str) -> bool:
	return call.startswith("issue edit 100") and "ai:implementation-failed" in call


def _is_noop_post(call: str) -> bool:
	return call.startswith("api repos/o/r/issues/100/comments -f body=")


def test_failed_comment_post_still_applies_label() -> None:
	proc, calls = _run_step(extra_env={"STUB_POST_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	label_idx = _index(calls, _is_label_edit)
	post_idx = _index(calls, _is_noop_post)
	assert label_idx != -1 and post_idx != -1, calls
	assert label_idx < post_idx, calls
	assert "Could not post the no-op comment on #100" in proc.stdout
	assert "<!-- ai:implement-noop:v1 issue=100 -->" in calls[post_idx]


@pytest.mark.parametrize("threshold", ["500", "99999999999999999999"])
def test_threshold_is_clamped_to_ten_hops(threshold: str) -> None:
	proc, calls = _run_step(threshold=threshold, extra_env={"STUB_ENDLESS": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "IMPL_NOOP_ANCESTRY_THRESHOLD clamped=10" in proc.stdout
	comment_reads = [c for c in calls if c.startswith("api repos/o/r/issues/") and "/comments --paginate" in c]
	assert len(comment_reads) == 10, calls
	assert sum(1 for c in calls if c.startswith("api user")) == 1, calls
	assert "(threshold=10)" in proc.stdout
	assert any(c.startswith("issue close 100") for c in calls), calls


def test_default_threshold_is_not_clamped() -> None:
	proc, _calls = _run_step()
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "clamped=10" not in proc.stdout
	assert "(threshold=2)" in proc.stdout


def test_untrusted_legacy_phrase_is_not_counted() -> None:
	proc, calls = _run_step(
		issues={100: "Re-issued from #99", 99: "Re-issued from #98"},
		comments={
			99: [{"user": {"login": "mallory"}, "body": "AI implementation produced no repository changes"}],
			98: [{"user": {"login": "mallory"}, "body": "x <!-- ai:implement-noop:v1 issue=98 -->"}],
		},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Ancestor no-op count for #100: 0" in proc.stdout
	assert not any(c.startswith("issue close") for c in calls), calls
	assert _index(calls, _is_label_edit) != -1, calls


def test_unresolved_login_counts_nothing() -> None:
	proc, calls = _run_step(
		threshold="1",
		issues={100: "Re-issued from #99"},
		comments={99: [{"user": {"login": TRUSTED_LOGIN}, "body": "x <!-- ai:implement-noop:v1 issue=99 -->"}]},
		extra_env={"STUB_USER_FAIL": "1"},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Pipeline login unavailable" in proc.stdout
	assert "Ancestor no-op count for #100: 0" in proc.stdout
	assert not any(c.startswith("issue close") for c in calls), calls
	assert _index(calls, _is_label_edit) != -1, calls


def test_invalid_login_counts_nothing() -> None:
	proc, calls = _run_step(
		threshold="1",
		issues={100: "Re-issued from #99"},
		comments={99: [{"user": {"login": TRUSTED_LOGIN}, "body": "x <!-- ai:implement-noop:v1 issue=99 -->"}]},
		extra_env={"STUB_LOGIN": "evil user or true"},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Pipeline login failed validation" in proc.stdout
	assert not any(c.startswith("issue close") for c in calls), calls


def test_trusted_legacy_phrase_still_counts() -> None:
	proc, calls = _run_step(
		threshold="1",
		issues={100: "Re-issued from #99"},
		comments={99: [{"user": {"login": TRUSTED_LOGIN}, "body": "AI implementation Produced No Repository Changes"}]},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Ancestor no-op count for #100: 1" in proc.stdout
	assert any(c.startswith("issue close 100") for c in calls), calls


def test_underscore_login_is_trusted() -> None:
	proc, calls = _run_step(
		threshold="1",
		issues={100: "Re-issued from #99"},
		comments={99: [{"user": {"login": "pipeline_bot"}, "body": "x <!-- ai:implement-noop:v1 issue=99 -->"}]},
		extra_env={"STUB_LOGIN": "pipeline_bot"},
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Pipeline login" not in proc.stdout
	assert "Ancestor no-op count for #100: 1" in proc.stdout
	assert any(c.startswith("issue close 100") for c in calls), calls
