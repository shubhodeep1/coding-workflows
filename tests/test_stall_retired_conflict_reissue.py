"""Issue #6680: stall recovery re-issues a PR whose only unresolvable conflict is
a retired host-only file the base no longer has.

Covers the pure classifier in ``scripts/orchestrate_lib.py``, its
``retired-conflict-check`` CLI, the poller helper
``_stall_retired_host_only_conflict_check`` against a scratch git origin, the
call-site wiring in both stall-recovery paths, and the unchanged fail-closed
resolver sandbox check.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
POLLER = SCRIPTS / "orchestrate_poll_process.sh"
RETIRED_HELPER = SCRIPTS / "orchestrate_stall_retired_conflict.sh"
sys.path.insert(0, str(SCRIPTS))

import orchestrate_lib as lib  # noqa: E402
import review_untrusted_workspace as ruw  # noqa: E402

RETIRED = ".claude/scripts/permission_prompts.py"
LIVE_HOOK = ".claude/hooks/pr_merge_status_guard.py"
SHA = "a" * 64
MANIFEST = f"# comment\n\n{RETIRED} {SHA}\n.claude/scripts/edit_comment.py {SHA} {'b' * 64}\n"


def classify(paths, base_present=(), manifest=MANIFEST):
	return lib.classify_retired_host_only_conflicts(paths, manifest, list(base_present), ruw.allowed)


# --- classifier ---------------------------------------------------------------


def test_retired_path_absent_from_base_reissues() -> None:
	result = classify([RETIRED])
	assert result["decision"] == "reissue"
	assert result["retired_paths"] == [RETIRED] and result["blocking_paths"] == []


def test_retired_path_plus_ordinary_conflict_reissues() -> None:
	result = classify([RETIRED, "scripts/review_apply_fixes.sh"])
	assert result["decision"] == "reissue"
	assert result["other_paths"] == ["scripts/review_apply_fixes.sh"]


def test_retired_path_present_on_base_keeps_resolver() -> None:
	result = classify([RETIRED], base_present=[RETIRED])
	assert result["decision"] == "no_match" and result["reason"] == "retired_present_on_base"


@pytest.mark.parametrize("paths", [[LIVE_HOOK], [LIVE_HOOK, RETIRED]])
def test_live_host_only_conflict_keeps_resolver(paths) -> None:
	result = classify(paths)
	assert result["decision"] == "no_match" and result["reason"] == "host_only_not_retired"
	assert result["blocking_paths"] == [LIVE_HOOK]


def test_only_sandbox_allowed_paths_keeps_resolver() -> None:
	result = classify(["scripts/a.py", "README.md"])
	assert result["decision"] == "no_match" and result["reason"] == "no_host_only"


@pytest.mark.parametrize("paths", [[], ["../etc/passwd"], ["a//b.py"], ["bad name.py"], ["-x.py"], ["a\nb.py"]])
def test_unsafe_or_empty_conflict_paths_are_unavailable(paths) -> None:
	assert classify(paths)["decision"] == "unavailable"


@pytest.mark.parametrize("manifest", [f"{RETIRED}\n", f"{RETIRED} nothex\n", f"../x {SHA}\n"])
def test_malformed_manifest_is_unavailable(manifest) -> None:
	result = classify([RETIRED], manifest=manifest)
	assert result["decision"] == "unavailable" and result["reason"] == "manifest_malformed"


def test_policy_error_is_unavailable() -> None:
	def boom(_name):
		raise RuntimeError("policy")

	result = lib.classify_retired_host_only_conflicts([RETIRED], MANIFEST, [], boom)
	assert result["decision"] == "unavailable" and result["reason"] == "policy_error"


def test_shipped_manifest_parses() -> None:
	text = (REPO_ROOT / "workflow-templates" / "retired_files.txt").read_text(encoding="utf-8")
	retired = lib.parse_retired_files_manifest(text)
	assert retired and RETIRED in retired
	# Every shipped entry is host-only, so the classifier can act on it.
	assert all(not ruw.allowed(path) for path in retired)


# --- CLI ----------------------------------------------------------------------


def _support(tmp_path: Path, *, manifest: str | None = MANIFEST, module: bool = True) -> Path:
	support = tmp_path / "support"
	(support / "scripts").mkdir(parents=True)
	(support / "workflow-templates").mkdir()
	shutil.copy2(SCRIPTS / "orchestrate_lib.py", support / "scripts" / "orchestrate_lib.py")
	if module:
		shutil.copy2(SCRIPTS / "review_untrusted_workspace.py", support / "scripts" / "review_untrusted_workspace.py")
	if manifest is not None:
		(support / "workflow-templates" / "retired_files.txt").write_text(manifest, encoding="utf-8")
	return support


def _run_cli(tmp_path: Path, support: Path, paths: list[str], base_present: list[str] = ()) -> dict:
	conflicts = tmp_path / "conflicts.txt"
	present = tmp_path / "present.txt"
	conflicts.write_text("".join(p + "\n" for p in paths), encoding="utf-8")
	present.write_text("".join(p + "\n" for p in base_present), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, "-I", "-B", str(support / "scripts" / "orchestrate_lib.py"), "retired-conflict-check",
			"--support-dir", str(support), "--conflict-paths-file", str(conflicts), "--base-present-file", str(present)],
		capture_output=True, text=True, env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}, check=False,
	)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


def test_cli_reissue(tmp_path: Path) -> None:
	assert _run_cli(tmp_path, _support(tmp_path), [RETIRED])["decision"] == "reissue"


def test_cli_missing_manifest_is_unavailable(tmp_path: Path) -> None:
	result = _run_cli(tmp_path, _support(tmp_path, manifest=None), [RETIRED])
	assert result["decision"] == "unavailable" and result["reason"] == "support_untrusted"


def test_cli_symlinked_manifest_is_unavailable(tmp_path: Path) -> None:
	support = _support(tmp_path, manifest=None)
	real = tmp_path / "elsewhere.txt"
	real.write_text(MANIFEST, encoding="utf-8")
	(support / "workflow-templates" / "retired_files.txt").symlink_to(real)
	assert _run_cli(tmp_path, support, [RETIRED])["decision"] == "unavailable"


def test_cli_missing_policy_module_is_unavailable(tmp_path: Path) -> None:
	assert _run_cli(tmp_path, _support(tmp_path, module=False), [RETIRED])["decision"] == "unavailable"


# --- resolver fail-closed check stays unchanged ---------------------------------


def test_resolver_check_paths_still_reports_retired_path_host_only(tmp_path: Path) -> None:
	host = tmp_path / "host"
	host.mkdir()
	paths = tmp_path / "paths.txt"
	report = tmp_path / "report.txt"
	paths.write_text(RETIRED + "\n", encoding="utf-8")
	result = subprocess.run(
		[sys.executable, "-B", str(SCRIPTS / "review_untrusted_workspace.py"), "check-paths", str(host), str(paths), str(report)],
		capture_output=True, text=True, check=False,
	)
	assert result.returncode == 1
	assert report.read_text(encoding="utf-8") == f"host_only\t{RETIRED}\n"


def test_resolver_never_reads_the_retired_manifest() -> None:
	assert "retired_files" not in (SCRIPTS / "review_conflict_resolve.sh").read_text(encoding="utf-8")
	assert "retired_files" not in (SCRIPTS / "review_untrusted_workspace.py").read_text(encoding="utf-8")


# --- call-site wiring -------------------------------------------------------------


POLLER_TEXT = POLLER.read_text(encoding="utf-8")
RETIRED_HELPER_TEXT = RETIRED_HELPER.read_text(encoding="utf-8")


def test_managed_resolve_merge_conflict_reroutes_before_dispatch() -> None:
	start = POLLER_TEXT.index('    resolve_merge_conflict)\n      local target_pr="${STALL_JUDGE_TARGET_PR:-}"')
	dispatch = POLLER_TEXT.index('_dispatch_review_for_conflicts "${target_pr}" "${head_ref}"', start)
	block = POLLER_TEXT[start:dispatch]
	check = block.index('_stall_retired_host_only_conflict_check "${issue_num}" "${target_pr}" "${pr_json}"')
	assert check < block.index("update-branch")
	assert '"close_and_reissue"' in block[check:]


def test_retrigger_review_override_keeps_reissue_outcome() -> None:
	call = POLLER_TEXT.index('execute_stall_recovery_action "${issue_num}" "${phase}" "resolve_merge_conflict" "${recovery_count}" "${local_id}" "${stall_minutes}" || _rtr_rc=$?')
	following = POLLER_TEXT[call:call + 600]
	assert 'if [ "${STALL_RECOVERY_EFFECTIVE_ACTION}" = "close_and_reissue" ]; then' in following


def test_managed_open_pr_guard_reroutes_before_dispatch() -> None:
	dispatch = POLLER_TEXT.index('_dispatch_review_for_conflicts "${_lpr_num}" "${_opr_head_ref}" || _opr_dispatch_rc=$?')
	block = POLLER_TEXT[dispatch - 1500:dispatch]
	assert '_stall_retired_host_only_conflict_check "${issue_num}" "${_lpr_num}" "${_opr_json}"' in block
	assert '"${STALL_RETIRED_CONFLICT_REISSUE_FN}" "${issue_num}" "${phase}" "close_and_reissue"' in block


def test_standalone_guard_reroutes_to_close_and_reissue_case() -> None:
	guard = POLLER_TEXT.index('&& _stall_retired_host_only_conflict_check "${issue_num}" "${STALL_CONFLICT_PR_NUM}" "${_std_retired_pr_json}"; then')
	reroute = POLLER_TEXT.index('action="close_and_reissue"', guard)
	dispatch = POLLER_TEXT.index('_dispatch_review_for_conflicts "${STALL_CONFLICT_PR_NUM}" "${STALL_CONFLICT_HEAD_REF}"', guard)
	case_start = POLLER_TEXT.index('    case "${action}" in\n      run_stall_judge)', guard)
	reissue_case = POLLER_TEXT.index("      close_and_reissue)\n", case_start)
	assert guard < reroute < dispatch < case_start < reissue_case
	assert "elif _check_open_pr_conflict_guard" in POLLER_TEXT[reroute:dispatch]
	# The full REST payload cached this iteration is reused (no refetch).
	assert '_std_retired_pr_json="${_STD_ITER_PR_JSON_CACHED}"' in POLLER_TEXT[guard - 800:guard]


def test_both_reissue_bodies_append_issue_bound_guidance() -> None:
	assert POLLER_TEXT.count('[ "${STALL_REISSUE_EXTRA_GUIDANCE_ISSUE}" = "${issue_num}" ]') == 2
	assert 'close_linked_pr "${issue_num}" "${_stall_reissue_close_msg}"' in POLLER_TEXT
	assert 'close_linked_pr "${issue_num}" "${_std_reissue_close_msg}"' in POLLER_TEXT
	assert POLLER_TEXT.count('orig_body="$(_stall_retired_conflict_reissue_body "${orig_body}" "${STALL_RETIRED_CONFLICT_BASE}")"') == 2


def test_both_reissue_cases_bypass_noop_cap_only_for_verified_retired_conflicts() -> None:
	for case_anchor, next_case in (
		("    close_and_reissue)\n      # Belt-and-braces ancestor-chain", "    skip)\n"),
		("      close_and_reissue)\n        # Belt-and-braces ancestor-chain", "      skip)\n"),
	):
		start = POLLER_TEXT.index(case_anchor)
		block = POLLER_TEXT[start:POLLER_TEXT.index(next_case, start)]
		assert block.index('"${STALL_REISSUE_EXTRA_GUIDANCE_ISSUE:-}" != "${issue_num}"') < block.index("Ancestor-chain no-op cap reached")
		assert block.index('orig_body="$(printf') < block.index('orig_body="$(_stall_retired_conflict_reissue_body') < block.index('new_body="$(cat <<REISSUE_EOF')


@pytest.mark.parametrize(
	("base", "expected_header"),
	[("main", ""), ("orchestrator/project-7", "- **Target branch:** `orchestrator/project-7`")],
)
def test_retired_reissue_retargets_stale_issue_header(base: str, expected_header: str) -> None:
	function = _extract_function("_stall_retired_conflict_reissue_body")
	body = "<!-- workflow-failure-heal:fp=old -->\n- **Target branch:** `ai/issue-7`\nTarget branch: stable\n\nKeep this work."
	result = subprocess.run(
		["bash", "-c", function + '\n_stall_retired_conflict_reissue_body "$1" "$2"', "bash", body, base],
		capture_output=True, text=True, check=False,
	)
	assert result.returncode == 0, result.stderr
	assert "ai/issue-7" not in result.stdout and "Target branch: stable" not in result.stdout
	assert result.stdout.count("Target branch:") == (1 if expected_header else 0)
	assert result.stdout.startswith("<!-- workflow-failure-heal:fp=old -->")
	if expected_header:
		assert result.stdout.rstrip().endswith(expected_header)
	assert "Keep this work." in result.stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required for issue JSON parsing")
@pytest.mark.parametrize("recovery_mode", ["managed", "standalone"])
@pytest.mark.parametrize("base", ["main", "orchestrator/project-7"])
@pytest.mark.parametrize(("retired_guidance", "create_fails", "empty_title"), [(True, False, False), (False, False, False), (True, True, False), (True, False, True)])
def test_retired_reissue_with_noop_ancestors_creates_issue_on_pr_base(tmp_path: Path, recovery_mode: str, base: str, retired_guidance: bool, create_fails: bool, empty_title: bool) -> None:
	if recovery_mode == "managed":
		start = POLLER_TEXT.index("    close_and_reissue)\n      # Belt-and-braces ancestor-chain")
		stop = POLLER_TEXT.index("    skip)\n", start)
	else:
		start = POLLER_TEXT.index("      close_and_reissue)\n        # Belt-and-braces ancestor-chain")
		stop = POLLER_TEXT.index("      skip)\n", start)
	case_body = POLLER_TEXT[start:stop]
	issue_body = "- **Target branch:** `ai/issue-7`\nKeep this work."
	issue_json = json.dumps({"title": "" if empty_title else "Original", "body": issue_body, "heal": False})
	script = """set -euo pipefail
count_noop_ancestors() { printf '2\\n'; }
ensure_label_exists() { :; }
close_linked_pr() { printf 'pr_closed\\n' >> "$CAPTURED_ACTIONS_FILE"; }
surface_reissue_closed_without_pr() { printf 'surfaced\\n' >> "$CAPTURED_ACTIONS_FILE"; }
tg_notify() { :; }
tg_notify_issue() { :; }
_gh_url() { :; }
engine_label_create_args() { :; }
write_standalone_state_json() { :; }
gh_retry() {
  if [ "$1" = _safe_gh_jq ]; then
    printf '%s\\n' "$ORIG_ISSUE_JSON"
  elif [ "$1" = gh ] && [ "$2" = issue ] && [ "$3" = create ]; then
    printf 'create\n' >> "$CAPTURED_CREATES_FILE"
    if [ "$CREATE_FAILS" = true ]; then return 1; fi
    while [ "$#" -gt 0 ]; do
      if [ "$1" = --body ]; then
        printf '%s\\n' "$2" > "$CAPTURED_ISSUE_BODY_FILE"
        break
      fi
      shift
    done
    printf 'https://github.com/o/r/issues/99\\n'
  elif [ "$1" = gh ] && [ "$2" = issue ] && { [ "$3" = edit ] || [ "$3" = close ]; }; then
    printf 'issue_%s\\n' "$3" >> "$CAPTURED_ACTIONS_FILE"
  fi
}
""" + _extract_function("_stall_retired_conflict_reissue_body") + """
reissue_case() {
  local issue_num=7 phase=review-blocked recovery_count=1 local_id='' stall_minutes=70
  local elapsed_minutes=70 labels_json='[]' updated_state='{}' state_comment_id=''
  local STALL_REISSUE_EXTRA_GUIDANCE_ISSUE="$RETIRE_ISSUE" STALL_REISSUE_EXTRA_GUIDANCE='Review changed files'
  local STALL_RETIRED_CONFLICT_CLOSE_MESSAGE='Retired conflict' STALL_RETIRED_CONFLICT_BASE="$PR_BASE"
  local took_action=''
  local MAX_IMPL_NOOP_REISSUES=2 GITHUB_REPOSITORY=o/r WAVE_IDX=0
  for REISSUE_TEST_PASS in 1; do
    case close_and_reissue in
""" + case_body + """
    esac
  done
}
STALL_RECOVERY_SHOULD_INCREMENT=''
reissue_case
printf 'INCREMENT=%s\n' "${STALL_RECOVERY_SHOULD_INCREMENT}"
"""
	created_body_file = tmp_path / "replacement-body.txt"
	actions_file = tmp_path / "actions.txt"
	creates_file = tmp_path / "creates.txt"
	result = subprocess.run(
		["bash", "-c", script], capture_output=True, text=True, check=False,
		env={**os.environ, "ORIG_ISSUE_JSON": issue_json, "PR_BASE": base,
			"RETIRE_ISSUE": "7" if retired_guidance else "8", "CAPTURED_ISSUE_BODY_FILE": str(created_body_file),
			"CAPTURED_ACTIONS_FILE": str(actions_file), "CAPTURED_CREATES_FILE": str(creates_file), "CREATE_FAILS": "true" if create_fails else "false"},
	)
	if create_fails or empty_title:
		assert result.returncode == 0, result.stderr + result.stdout
		assert not created_body_file.exists()
		assert not actions_file.exists(), "failed creation must not close the PR or source issue"
		# An unreadable source title skips the create call entirely.
		assert creates_file.exists() == (not empty_title)
		if recovery_mode == "managed":
			# A failed managed reissue spends one recovery attempt.
			assert "INCREMENT=true" in result.stdout
		return
	assert result.returncode == 0, result.stderr + result.stdout
	if not retired_guidance:
		assert not created_body_file.exists()
		assert "Ancestor-chain no-op cap reached" in result.stdout
		return
	assert created_body_file.exists(), result.stderr
	assert actions_file.read_text(encoding="utf-8").splitlines()[:2] == ["surfaced", "pr_closed"]
	created_body = created_body_file.read_text(encoding="utf-8")
	assert "Keep this work." in created_body and "Review changed files" in created_body
	assert "ai/issue-7" not in created_body
	if base == "main":
		assert "Target branch:" not in created_body
	else:
		assert created_body.count("Target branch:") == 1
		assert f"- **Target branch:** `{base}`" in created_body


# --- poller helper against a scratch git origin ---------------------------------


def _extract_function(name: str) -> str:
	# The issue #6680 helpers live in their own sourced file; the rest of the
	# extracted functions are defined in the poller itself.
	for text in (RETIRED_HELPER_TEXT, POLLER_TEXT):
		match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
		if match:
			return match.group(0)
	raise AssertionError(name)


HELPER_SOURCE = "\n".join(_extract_function(n) for n in (
	"_pr_json_closes_issue",
	"_pr_json_implements_issue",
	"_pr_json_is_issue_implementation_pr",
	"_list_integration_conflict_files",
	"_stall_retired_conflict_branch_ok",
	"_stall_retired_host_only_conflict_check",
))

GIT_ENV = {
	"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
	"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
	"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
	env = {**os.environ, **GIT_ENV}
	for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
		env.pop(key, None)
	return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def _scratch(tmp_path: Path, *, base_deletes: str, conflict_file: str = RETIRED) -> tuple[Path, str]:
	origin = tmp_path / "origin.git"
	_git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
	work = tmp_path / "work"
	_git(tmp_path, "clone", "-q", str(origin), str(work))
	for rel in (conflict_file, "scripts/a.py"):
		(work / rel).parent.mkdir(parents=True, exist_ok=True)
		(work / rel).write_text("base\n", encoding="utf-8")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "base")
	_git(work, "push", "-q", "origin", "HEAD:main")
	_git(work, "checkout", "-qb", "ai/issue-7")
	(work / conflict_file).write_text("head edit\n", encoding="utf-8")
	(work / "scripts/a.py").write_text("head\n", encoding="utf-8")
	_git(work, "commit", "-qam", "head")
	_git(work, "push", "-q", "origin", "ai/issue-7")
	head_sha = _git(work, "rev-parse", "HEAD")
	_git(work, "checkout", "-q", "main")
	if base_deletes:
		_git(work, "rm", "-q", conflict_file)
	else:
		(work / conflict_file).write_text("base edit\n", encoding="utf-8")
	_git(work, "commit", "-qam", "base change", "--allow-empty")
	_git(work, "push", "-q", "origin", "main")
	poller = tmp_path / "poller"
	_git(tmp_path, "clone", "-q", str(origin), str(poller))
	return poller, head_sha


def _run_helper(tmp_path: Path, poller: Path, pr: dict, *, support: bool = True, extra_env: dict | None = None):
	workspace = tmp_path / "ws"
	workspace.mkdir(exist_ok=True)
	if support:
		src = workspace / ".codex-workflow-src"
		if not src.exists():
			(src / "scripts").mkdir(parents=True)
			(src / "workflow-templates").mkdir()
			shutil.copy2(SCRIPTS / "orchestrate_lib.py", src / "scripts" / "orchestrate_lib.py")
			shutil.copy2(SCRIPTS / "review_untrusted_workspace.py", src / "scripts" / "review_untrusted_workspace.py")
			shutil.copy2(REPO_ROOT / "workflow-templates" / "retired_files.txt", src / "workflow-templates" / "retired_files.txt")
	pr_file = tmp_path / "pr.json"
	pr_file.write_text(json.dumps(pr), encoding="utf-8")
	script = (
		"set -uo pipefail\n"
		'_fetch_pr_json() { cat "${PR_FILE}"; }\n'
		+ HELPER_SOURCE
		+ '\nif _stall_retired_host_only_conflict_check 7 42 "$(cat "${PR_FILE}")"; then rc=0; else rc=1; fi\n'
		'printf "RC=%s\\nPATHS=%s\\nBASE=%s\\nISSUE=%s\\n" "$rc" "${STALL_RETIRED_CONFLICT_PATHS}" "${STALL_RETIRED_CONFLICT_BASE}" "${STALL_REISSUE_EXTRA_GUIDANCE_ISSUE:-}"\n'
		'printf "GUIDANCE=%s\\n" "${STALL_REISSUE_EXTRA_GUIDANCE}"\n'
	)
	env = {**os.environ, **GIT_ENV, "GITHUB_WORKSPACE": str(workspace), "GITHUB_REPOSITORY": "o/r",
		"RUNTIME_DIR": str(tmp_path), "PR_FILE": str(pr_file), **(extra_env or {})}
	for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "STALL_RETIRED_CONFLICT_REISSUE_ENABLED"):
		if key not in (extra_env or {}):
			env.pop(key, None)
	return subprocess.run(["bash", "-c", script], cwd=poller, env=env, capture_output=True, text=True, check=False)


def _pr(head_sha: str, *, repo: str = "o/r", body: str = "") -> dict:
	return {"state": "open", "body": body, "head": {"ref": "ai/issue-7", "sha": head_sha, "repo": {"full_name": repo}}, "base": {"ref": "main"}}


needs_tools = pytest.mark.skipif(shutil.which("jq") is None or shutil.which("git") is None, reason="jq and git are required")


@needs_tools
def test_helper_reissues_retired_conflict_absent_from_base(tmp_path: Path) -> None:
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	result = _run_helper(tmp_path, poller, _pr(head_sha))
	assert "RC=0" in result.stdout, result.stdout + result.stderr
	assert f"PATHS={RETIRED}" in result.stdout and "BASE=main" in result.stdout and "ISSUE=7" in result.stdout
	assert f"`{RETIRED}`" in result.stdout and "`scripts/a.py`" in result.stdout
	assert "outcome=reissue" in result.stdout
	assert "branch `ai/issue-7` kept" in result.stdout


@needs_tools
def test_helper_live_host_only_conflict_fails_closed(tmp_path: Path) -> None:
	poller, head_sha = _scratch(tmp_path, base_deletes="", conflict_file=LIVE_HOOK)
	result = _run_helper(tmp_path, poller, _pr(head_sha))
	assert "RC=1" in result.stdout and "reason=host_only_not_retired" in result.stdout, result.stdout + result.stderr


@needs_tools
def test_helper_head_moved_fails_closed(tmp_path: Path) -> None:
	poller, _head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	result = _run_helper(tmp_path, poller, _pr("c" * 40))
	assert "RC=1" in result.stdout and "reason=head_moved" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("awk_impl", ["mawk", "gawk"])
def test_list_integration_conflict_files_portable_across_awk(tmp_path: Path, awk_impl: str) -> None:
	# mawk 1.3.4 (Ubuntu's default awk) panics compiling an interval followed
	# by an optional group (`{40}(...{24})?`) and prints nothing, which made
	# the conflict list empty and every caller fail open as probe_unavailable.
	# Pin `awk` to each implementation via a PATH shim so the probe is checked
	# on both, wherever that implementation is installed.
	awk_path = shutil.which(awk_impl)
	if awk_path is None or shutil.which("git") is None:
		pytest.skip(f"{awk_impl} and git are required")
	shim_dir = tmp_path / "awk-shim"
	shim_dir.mkdir()
	(shim_dir / "awk").symlink_to(awk_path)
	poller, _head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	script = _extract_function("_list_integration_conflict_files") + '\n_list_integration_conflict_files ai/issue-7 main\n'
	env = {**os.environ, **GIT_ENV, "PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
	for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
		env.pop(key, None)
	result = subprocess.run(["bash", "-c", script], cwd=poller, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout.splitlines() == [RETIRED], result.stdout + result.stderr


@needs_tools
def test_helper_kill_switch_fails_closed(tmp_path: Path) -> None:
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	result = _run_helper(tmp_path, poller, _pr(head_sha), extra_env={"STALL_RETIRED_CONFLICT_REISSUE_ENABLED": "false"})
	assert "RC=1" in result.stdout and "reason=disabled" in result.stdout


@needs_tools
def test_helper_fork_head_fails_closed(tmp_path: Path) -> None:
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	result = _run_helper(tmp_path, poller, _pr(head_sha, repo="fork/r"))
	assert "RC=1" in result.stdout and "reason=head_not_same_repo" in result.stdout


def test_reissue_dispatch_fn_targets_the_stall_action_and_is_not_env_controlled() -> None:
	# The reroutes call execute_stall_recovery_action through a variable so
	# ShellCheck's dataflow analysis does not inline it at each new site.
	assert "declare -g STALL_RETIRED_CONFLICT_REISSUE_FN='execute_stall_recovery_action'" in POLLER_TEXT
	assert POLLER_TEXT.count('"${STALL_RETIRED_CONFLICT_REISSUE_FN}" "${issue_num}" "${phase}" "close_and_reissue"') == 3
	assert "${STALL_RETIRED_CONFLICT_REISSUE_FN:-" not in POLLER_TEXT


def test_reroutes_keep_the_nested_reissue_owner_hold_marker() -> None:
	# Issue #9733: the nested close_and_reissue hold re-check sets
	# close_and_reissue_skipped_pr_ai_hold; no reroute may overwrite it, and
	# invoke_stall_judge must skip its fallback dispatch on it.
	call = '"${STALL_RETIRED_CONFLICT_REISSUE_FN}" "${issue_num}" "${phase}" "close_and_reissue"'
	pos = 0
	for _ in range(3):
		pos = POLLER_TEXT.index(call, pos) + len(call)
		after = POLLER_TEXT[pos:POLLER_TEXT.index("return ", pos)]
		assert '[ "${STALL_RECOVERY_EFFECTIVE_ACTION:-}" = "close_and_reissue_skipped_pr_ai_hold" ]' in after, after
		assert '|| STALL_RECOVERY_EFFECTIVE_ACTION="close_and_reissue"' in after, after
	judge = POLLER_TEXT[POLLER_TEXT.index("invoke_stall_judge() {"):]
	fallback = judge.index('echo "::warning::resolve_merge_conflict dispatch failed')
	assert "resolve_merge_conflict_skipped_pr_ai_hold|close_and_reissue_skipped_pr_ai_hold)" in judge[:fallback]


def test_managed_dispatch_rb_judge_honours_owner_hold_before_dispatch() -> None:
	start = POLLER_TEXT.index("    dispatch_rb_judge)\n      # Autonomous escape from ai:review-blocked")
	dispatch = POLLER_TEXT.index('_dispatch_rb_judge_for_pr "${rb_pr_num}" "${issue_num}"', start)
	block = POLLER_TEXT[start:dispatch]
	hold = block.index('_stall_pr_ai_hold_reason "${STALL_IMPL_PR_JSON:-}"')
	assert hold < block.index('_stall_retired_host_only_conflict_check "${issue_num}" "${rb_pr_num}"')
	assert 'STALL_RECOVERY_EFFECTIVE_ACTION="dispatch_rb_judge_skipped_pr_ai_hold"' in block[hold:]
	assert "requested_action=dispatch_rb_judge" in block[hold:]


def test_standalone_dispatch_rb_judge_honours_owner_hold_before_reroute_and_dispatch() -> None:
	# Issue #9733: the standalone review-blocked rung re-checks the hold on the
	# REST payload it pre-resolves, before the retired-host-only reroute and
	# the case arm's _dispatch_rb_judge_for_pr.
	pre = POLLER_TEXT.index('    if [ "${action}" = "dispatch_rb_judge" ]; then\n      _std_rb_pre_resolved="true"')
	retired = POLLER_TEXT.index('_stall_retired_host_only_conflict_check "${issue_num}" "${_std_rb_pre_pr_num}"', pre)
	block = POLLER_TEXT[pre:retired]
	hold = block.index('_stall_pr_ai_hold_reason "${STALL_IMPL_PR_JSON:-}"')
	assert block.index('_std_rb_pre_pr_num="${STALL_IMPL_PR_NUM}"') < hold
	after = block[hold:]
	assert "reason=pr_ai_hold pr=${_std_rb_pre_pr_num}" in after
	assert "requested_action=dispatch_rb_judge" in after
	assert 'STALL_RECOVERY_SHOULD_INCREMENT="false"' in after
	assert 'write_standalone_state_json "${issue_num}" "${updated_state}" "${state_comment_id}"' in after
	assert "continue" in after
	case_start = POLLER_TEXT.index('    case "${action}" in\n      run_stall_judge)', retired)
	assert pre < retired < case_start


@needs_tools
def test_helper_fetch_failure_fails_closed(tmp_path: Path) -> None:
	# A failed refresh must not let cached (possibly stale) base refs decide.
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	_git(poller, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
	result = _run_helper(tmp_path, poller, _pr(head_sha))
	assert "RC=1" in result.stdout and "reason=fetch_failed" in result.stdout, result.stdout + result.stderr


@needs_tools
def test_helper_missing_support_fails_closed(tmp_path: Path) -> None:
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	result = _run_helper(tmp_path, poller, _pr(head_sha), support=False)
	assert "RC=1" in result.stdout and "reason=support_unavailable" in result.stdout


@needs_tools
def test_helper_cross_reference_pr_fails_closed(tmp_path: Path) -> None:
	# A PR that only mentions issue 7 (head ai/issue-8, no closing keyword)
	# is not issue 7's implementation PR, so it keeps the resolver path.
	poller, head_sha = _scratch(tmp_path, base_deletes=RETIRED)
	pr_other = _pr(head_sha, body="Refs #7")
	pr_other["head"]["ref"] = "ai/issue-8"
	result = _run_helper(tmp_path, poller, pr_other)
	assert "RC=1" in result.stdout and "reason=not_implementation_pr" in result.stdout, result.stdout + result.stderr


def test_poller_sources_helper_file_with_fail_closed_stubs() -> None:
	# The helper bodies moved out of the ~27,000-line poller so CI ShellCheck
	# checks them as their own file; the poller sources them and falls back
	# to stubs that keep the resolver dispatch when the file is missing.
	assert RETIRED_HELPER.stat().st_mode & 0o111
	for name in ("_stall_retired_conflict_branch_ok", "_stall_pr_json_may_conflict", "_stall_retired_host_only_conflict_check"):
		assert re.search(rf"^{name}\(\) \{{$", RETIRED_HELPER_TEXT, re.M), name
		assert not re.search(rf"^{name}\(\) \{{$", POLLER_TEXT, re.M), name
	assert 'source "${_OPP_RETIRED_CONFLICT_DIR}/orchestrate_stall_retired_conflict.sh"' in POLLER_TEXT
	assert "outcome=skip reason=helper_unavailable" in POLLER_TEXT
	workflow = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	# The optional staging loop may stage further helpers (issue #10834 adds
	# review_sweep_round_cap.sh), so only require this helper's membership.
	assert re.search(r"^\s*for f in (?:\S+ )*orchestrate_stall_retired_conflict\.sh(?: \S+)*; do$", workflow, re.M)


def test_poller_stub_fails_closed_when_helper_missing(tmp_path: Path) -> None:
	start = POLLER_TEXT.index("_OPP_RETIRED_CONFLICT_DIR=")
	end = POLLER_TEXT.index("\n_iso8601_to_epoch() {", start)
	block = POLLER_TEXT[start:end]
	script = "set -euo pipefail\n" + block + '\nif _stall_retired_host_only_conflict_check 7 42 "{}"; then echo RC=0; else echo RC=1; fi\n'
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=False)
	assert "RC=1" in result.stdout and "reason=helper_unavailable" in result.stdout, result.stdout + result.stderr


def test_helper_fails_closed_on_oversized_conflict_set() -> None:
	body = _extract_function("_stall_retired_host_only_conflict_check")
	assert "head -n 500" not in body
	assert "_srcc_skip too_many_conflicts" in body
	assert body.index("_srcc_skip too_many_conflicts") < body.index("retired-conflict-check")


# --- review-blocked rungs (ai:review-blocked ends here after the resolver fails closed) ---


def test_managed_dispatch_rb_judge_reroutes_before_judge_dispatch() -> None:
	start = POLLER_TEXT.index("    dispatch_rb_judge)\n      # Autonomous escape from ai:review-blocked")
	dispatch = POLLER_TEXT.index('_dispatch_rb_judge_for_pr "${rb_pr_num}" "${issue_num}"', start)
	block = POLLER_TEXT[start:dispatch]
	check = block.index('_stall_retired_host_only_conflict_check "${issue_num}" "${rb_pr_num}" "${STALL_IMPL_PR_JSON:-}"')
	assert block.index('_stall_pr_json_may_conflict "${STALL_IMPL_PR_JSON:-}"') < check
	assert '"${STALL_RETIRED_CONFLICT_REISSUE_FN}" "${issue_num}" "${phase}" "close_and_reissue"' in block[check:]
	assert 'STALL_RECOVERY_EFFECTIVE_ACTION="close_and_reissue"' in block[check:]


def test_standalone_dispatch_rb_judge_reroutes_to_close_and_reissue_case() -> None:
	pre = POLLER_TEXT.index('    if [ "${action}" = "dispatch_rb_judge" ]; then\n      _std_rb_pre_resolved="true"')
	check = POLLER_TEXT.index('_stall_retired_host_only_conflict_check "${issue_num}" "${_std_rb_pre_pr_num}" "${STALL_IMPL_PR_JSON:-}"', pre)
	reroute = POLLER_TEXT.index('action="close_and_reissue"', check)
	case_start = POLLER_TEXT.index('    case "${action}" in\n      run_stall_judge)', reroute)
	rb_case = POLLER_TEXT.index("      dispatch_rb_judge)\n", case_start)
	reissue_case = POLLER_TEXT.index("      close_and_reissue)\n", case_start)
	assert pre < check < reroute < case_start < reissue_case
	# The case reuses the pre-resolved PR instead of a second lookup.
	assert '_std_rb_pr_num="${_std_rb_pre_pr_num}"' in POLLER_TEXT[rb_case:rb_case + 1200]


def test_managed_review_blocked_predispatch_skips_futile_resolver() -> None:
	dispatch = POLLER_TEXT.index('_dispatch_review_for_conflicts "${RB_PR}" "${RB_HEAD_REF_PRECHECK}"')
	block = POLLER_TEXT[dispatch - 2500:dispatch]
	check = block.index('_stall_retired_host_only_conflict_check "${rb_issue}" "${RB_PR}" "${_rb_pr_json}"')
	assert "continue" in block[check:block.index('if [ "${RB_SHOULD_PREDISPATCH}" = "true" ] && [ -n "${RB_HEAD_REF_PRECHECK}" ]')]


@needs_tools
@pytest.mark.parametrize(
	("pr", "expected_rc"),
	[
		({"mergeable": True, "mergeable_state": "clean"}, 1),
		({"mergeable": True, "mergeable_state": "dirty"}, 0),
		({"mergeable": False, "mergeable_state": "dirty"}, 0),
		({"mergeable": None, "mergeable_state": "unknown"}, 0),
		({}, 0),
	],
)
def test_may_conflict_prefilter_only_skips_known_clean(pr: dict, expected_rc: int) -> None:
	script = _extract_function("_stall_pr_json_may_conflict") + '\n_stall_pr_json_may_conflict "$1"\n'
	result = subprocess.run(["bash", "-c", script, "bash", json.dumps(pr)], capture_output=True, text=True, check=False)
	assert result.returncode == expected_rc, result.stderr
