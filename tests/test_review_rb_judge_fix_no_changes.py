"""A review-blocked judge ``fix`` that changes no file is not a merge (issue #10738).

tele-funtoken-msg-scoring PR #5923: the judge decided ``fix`` for a named
BLOCKER, its fix pass changed nothing, and ``scripts/review_rb_judge.sh``
"treated it as merge": a green head gate and ``ai:ready-to-merge`` on a head
with two failing tests. The script now retries the fix pass once in the same
run and then records ``judge_action=fix_failed`` with a failing head gate and
a trusted marker that counts against ``MAX_REVIEW_BLOCKED_RETRIES``.

These tests run the ``rb-judge fix no-change (#10738)`` block extracted from
the script with a fake ``gh`` on PATH and stubbed helpers.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "review_rb_judge.sh"
COMMENT_STEP = REPO_ROOT / "scripts" / "review_autofix_step_post_review_blocked_comment.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
README = REPO_ROOT / "README.md"
BEGIN = "# BEGIN rb-judge fix no-change (#10738)"
END = "# END rb-judge fix no-change (#10738)"
SITES = ("Judge staged no effective changes. Treating as merge.", "Judge produced no file changes. Treating as merge.")

JUDGED = "a" * 40
OTHER = "b" * 40
MARKER = "<!-- ai:rb-judge-fix-no-change:v1 pr=42 head={head} -->"
BLOCKER_SUMMARY = "SEVERITY: BLOCKER: tests/test_ft_games_promo_templates.py:814-823 missing _promo_no_account_footer_present stub"

pytestmark = pytest.mark.skipif(shutil.which("python3") is None, reason="python3 is required by the scan")

FAKE_GH = r'''#!/usr/bin/env bash
python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "$@" >> "${FAKE_GH_LOG}"
if [ "${1:-}" = "api" ] && [ "${2:-}" = "user" ]; then
  printf '%s\n' "${FAKE_LOGIN:-}"
fi
exit 0
'''

STUBS = r'''
rb_judge_post_issue_comment() {
  local arg
  for arg in "$@"; do
    case "${arg}" in body=*) printf '%s\n===END===\n' "${arg#body=}" >> "${FAKE_POSTS}" ;; esac
  done
  [ "${FAKE_POST_FAIL:-0}" != "1" ]
}
review_head_gate_post_status() { echo "status $*" >> "${CALL_LOG}"; }
ensure_label_exists() { echo "ensure_label $*" >> "${CALL_LOG}"; }
gh_retry() { echo "gh_retry $*" >> "${CALL_LOG}"; }
'''


def _text() -> str:
	return SCRIPT.read_text(encoding="utf-8")


def _block() -> str:
	text = _text()
	start = text.index(BEGIN)
	end = text.index(END, start) + len(END)
	return text[start:end]


def _marker_comment(head: str = JUDGED, author: str = "github-actions[bot]", pr: str = "42") -> dict:
	return {"author": author, "created_at": "2026-11-30T11:37:30Z",
		"body": f"**Review-blocked judge: fix produced no changes**\n\n<!-- ai:rb-judge-fix-no-change:v1 pr={pr} head={head} -->"}


def _run(tmp_path: Path, tail: str, *, comments: list | None = None, **env_overrides: str) -> dict:
	run_dir = tmp_path / f"run{len(list(tmp_path.glob('run*')))}"
	run_dir.mkdir()
	bin_dir = run_dir / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	paths = {name: run_dir / name for name in ("gh_calls.log", "posts.txt", "calls.log", "github_output")}
	for path in paths.values():
		path.write_text("", encoding="utf-8")
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE="1", RUNTIME_DIR=str(run_dir),
		REPOSITORY="o/r", PR_NUMBER="42", RB_JUDGED_HEAD_SHA=JUDGED, PR_COMMENTS=json.dumps(comments or []),
		RB_JUDGE_COMMENTS_INCOMPLETE="false", RB_SECURITY_MODE="false", RB_SECURITY_FORCED_FIX="false",
		MAX_REVIEW_BLOCKED_RETRIES="2", RETRY_COUNT="0", IS_FINAL="false", RB_ACTION="fix", RB_REMAINING=BLOCKER_SUMMARY,
		GITHUB_OUTPUT=str(paths["github_output"]), FAKE_GH_LOG=str(paths["gh_calls.log"]), FAKE_POSTS=str(paths["posts.txt"]),
		CALL_LOG=str(paths["calls.log"]))
	env.pop("RB_JUDGE_FIX_NO_CHANGE_RETRIES", None)
	env.update(env_overrides)
	script = "set -euo pipefail\n" + STUBS + _block() + "\n" + tail
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120, check=False)
	posts = [post.strip("\n") for post in paths["posts.txt"].read_text(encoding="utf-8").split("===END===") if post.strip()]
	calls = [json.loads(line) for line in paths["gh_calls.log"].read_text(encoding="utf-8").splitlines() if line]
	output_lines = paths["github_output"].read_text(encoding="utf-8").splitlines()
	return {
		"result": result, "posts": posts, "gh_calls": calls, "output_lines": output_lines,
		"outputs": dict(line.split("=", 1) for line in output_lines if "=" in line),
		"calls": paths["calls.log"].read_text(encoding="utf-8").splitlines(),
	}


def _stdout_value(run: dict, key: str) -> str:
	lines = [line for line in run["result"].stdout.splitlines() if line.startswith(f"{key}=")]
	assert lines, run["result"].stdout + run["result"].stderr
	return lines[-1].split("=", 1)[1]


# ---------------------------------------------------------------------------
# Severity classifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("summary", "expected"), [
	(BLOCKER_SUMMARY, "blocking 1"),
	("1. Critical: auth bypass\n2. high - missing validation", "blocking 2"),
	("SEVERITY: HiGh: the retry loop never ends", "blocking 1"),
	("NIT: rename variable; LOW: docstring", "nonblocking 0"),
	("MEDIUM: missing log line", "nonblocking 0"),
	# An empty, missing or null summary on a `fix` verdict names nothing: fail closed (AD-2).
	("", "unclassified 0"),
	("   \n\t", "unclassified 0"),
	("None.", "nonblocking 0"),
	("N/A", "nonblocking 0"),
	("No remaining issues.", "nonblocking 0"),
	("The highlight helper should follow the blockers-free convention", "unclassified 0"),
	("The new helper is not wired into the caller", "unclassified 0"),
	# The judge prompt's own vocabulary is BLOCKER|MAJOR|NIT.
	("SEVERITY: MAJOR: helper not wired into the caller", "blocking 1"),
	("SEVERITY: MAJOR: helper not wired\nSEVERITY: NIT: wording", "blocking 1"),
	("SEVERITY: BLOCKER: high risk of data loss", "blocking 1"),
	# A bare low-severity word in prose is not a label: fail closed.
	("A low-level helper panics on empty input", "unclassified 0"),
	("The helper is not wired into the caller\nNIT: wording", "unclassified 0"),
	("- NIT: wording\n2) (low) docstring\nSEVERITY: MEDIUM: missing log line\nLOW - typo", "nonblocking 0"),
	# A blocking word inside a labelled MEDIUM / LOW / NIT line is not a blocker.
	("NIT: high-level docstring wording", "nonblocking 0"),
	("LOW: comment on the critical path", "nonblocking 0"),
	("SEVERITY: NIT: major version string in the changelog", "nonblocking 0"),
	("NIT: high-level wording\nHIGH: broken import", "blocking 1"),
	# A blocking item sharing one line with an earlier MEDIUM / LOW / NIT item still blocks.
	("NIT: rename variable; BLOCKER: tests fail with NameError", "blocking 1"),
	("SEVERITY: NIT: docstring; SEVERITY: BLOCKER: missing stub", "blocking 1"),
	("- LOW: typo. BLOCKER: missing stub", "blocking 1"),
	("MEDIUM: log line (high) priority", "blocking 1"),
	("NIT: wording; critical auth bypass; LOW: typo", "blocking 1"),
	("NIT: wording; LOW: docstring; MEDIUM: log line", "nonblocking 0"),
	# An unlabelled `;` segment after a MEDIUM / LOW / NIT item is its own unlabelled item (fail closed).
	("NIT: wording; the helper is not wired", "unclassified 0"),
	("NIT: rename foo; tests/test_x.py::test_y fails with NameError", "unclassified 0"),
	("SEVERITY: NIT: rename foo; also update the docstring", "unclassified 0"),
	# An unlabelled item matches blocking words with `grep -w`, so "high-level" blocks there (fail closed).
	("SEVERITY: NIT: rename foo; high-level docs are stale", "blocking 1"),
	# Prose after a `;` inside an unlabelled item stays part of that item.
	("The helper is not wired; also update the docstring", "unclassified 0"),
	# An explicit blocking severity at the end of a labelled item, or after a sentence boundary, blocks.
	("NIT: wording, SEVERITY: HIGH", "blocking 1"),
	("NIT: wording, severity high", "blocking 1"),
	("- LOW: typo. BLOCKER missing stub", "blocking 1"),
	("NIT: the log level is high", "nonblocking 0"),
	# The explicit severity or sentence-break word may be followed by any non-word character or the end.
	("NIT: wording, severity high \u2014 authentication bypass remains", "blocking 1"),
	("NIT: wording, severity high, see auth.py", "blocking 1"),
	("- LOW: typo. BLOCKER", "blocking 1"),
	("- LOW: typo. BLOCKER:", "blocking 1"),
	("NIT: wording. HIGH, see test_x", "blocking 1"),
	("NIT: wording. Critical.", "blocking 1"),
	("NIT: wording. High-level docs", "nonblocking 0"),
	("LOW: severity higher than expected wording", "nonblocking 0"),
	# Markdown emphasis around a blocking label inside a labelled item still blocks.
	("NIT: wording. **BLOCKER**: missing test stub", "blocking 1"),
	("NIT: wording, SEVERITY: **HIGH**", "blocking 1"),
	("LOW: typo; NIT: *(major)* regression", "blocking 1"),
	("NIT: rename `_high_level` helper", "nonblocking 0"),
	("NIT: wording. _BLOCKER_: missing test stub", "blocking 1"),
	# An `_` inside an identifier is not emphasis: "severity_high" never becomes "severityhigh".
	("NIT: rename the severity_high flag", "nonblocking 0"),
	# A Markdown code span around a blocking label inside a labelled item still blocks.
	("NIT: wording. SEVERITY: `BLOCKER`: missing test stub", "blocking 1"),
	("NIT: wording. `HIGH`: broken import", "blocking 1"),
	("NIT: rename `high_level` helper", "nonblocking 0"),
	# A code span around an identifier named after a severity word is not a label.
	("SEVERITY: NIT: Rename `major`: use a more descriptive name", "nonblocking 0"),
	("NIT: rename `high` - it shadows a builtin", "nonblocking 0"),
	("LOW: drop the (`critical`) suffix", "nonblocking 0"),
	("NIT: wording. `**BLOCKER**`: missing test stub", "blocking 1"),
])
def test_severity_classifier(tmp_path: Path, summary: str, expected: str) -> None:
	run = _run(tmp_path, 'echo "CLASS=$(rb_judge_remaining_severity_class)"', RB_REMAINING=summary)
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "CLASS") == expected


# ---------------------------------------------------------------------------
# Decide
# ---------------------------------------------------------------------------


DECIDE = 'echo "D0=$(rb_judge_fix_no_change_decide 0)"; echo "D1=$(rb_judge_fix_no_change_decide 1)"'


def test_blocking_summary_retries_once_then_fails(tmp_path: Path) -> None:
	run = _run(tmp_path, DECIDE)
	assert _stdout_value(run, "D0") == "retry_in_run"
	assert _stdout_value(run, "D1") == "fail"


def test_unclassified_summary_fails_closed(tmp_path: Path) -> None:
	run = _run(tmp_path, DECIDE, RB_REMAINING="The new helper is not wired into the caller")
	assert _stdout_value(run, "D0") == "retry_in_run"
	assert _stdout_value(run, "D1") == "fail"


@pytest.mark.parametrize("summary", ["", "  \n"])
def test_empty_summary_on_a_fix_does_not_merge(tmp_path: Path, summary: str) -> None:
	run = _run(tmp_path, DECIDE, RB_REMAINING=summary)
	assert _stdout_value(run, "D0") == "retry_in_run"
	assert _stdout_value(run, "D1") == "fail"


def test_zero_retries_fails_at_once_and_invalid_value_uses_one(tmp_path: Path) -> None:
	run = _run(tmp_path, DECIDE, RB_JUDGE_FIX_NO_CHANGE_RETRIES="0")
	assert _stdout_value(run, "D0") == "fail"
	run = _run(tmp_path, DECIDE + '; echo "R=$(rb_judge_fix_no_change_retries 2>/dev/null)"', RB_JUDGE_FIX_NO_CHANGE_RETRIES="lots")
	assert _stdout_value(run, "D0") == "retry_in_run"
	assert _stdout_value(run, "D1") == "fail"
	assert _stdout_value(run, "R") == "1"
	assert "RB_JUDGE_FIX_NO_CHANGE_RETRIES is not a whole number" in run["result"].stderr
	run = _run(tmp_path, 'echo "R=$(rb_judge_fix_no_change_retries)"', RB_JUDGE_FIX_NO_CHANGE_RETRIES="99")
	assert _stdout_value(run, "R") == "3"


def test_nit_only_summary_merges_as_today(tmp_path: Path) -> None:
	run = _run(tmp_path, DECIDE, RB_REMAINING="NIT: wording in a comment")
	assert _stdout_value(run, "D0") == "merge"
	assert _stdout_value(run, "D1") == "merge"


@pytest.mark.parametrize("flag", ["RB_SECURITY_MODE", "RB_SECURITY_FORCED_FIX"])
def test_security_branches_are_unchanged(tmp_path: Path, flag: str) -> None:
	run = _run(tmp_path, DECIDE, **{flag: "true"})
	assert _stdout_value(run, "D0") == "merge"
	assert _stdout_value(run, "D1") == "merge"


# ---------------------------------------------------------------------------
# Fail helper
# ---------------------------------------------------------------------------


def test_fail_posts_failure_gate_marker_and_fix_failed(tmp_path: Path) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_fail fix_pass")
	assert run["result"].returncode == 0, run["result"].stderr
	assert run["calls"] == [f"status o/r {JUDGED} failure judge fix produced no changes"]
	assert not any("success" in call or "ready-to-merge" in call for call in run["calls"])
	assert len(run["posts"]) == 1
	assert run["posts"][0].rstrip().endswith("\n" + MARKER.format(head=JUDGED))
	assert "retry 1 of 2" in run["posts"][0]
	assert run["output_lines"] == ["judge_action=fix_failed", "judge_skip_reason=fix_no_changes"]
	assert "judge_handled=true" not in run["output_lines"]
	assert f"RB_JUDGE_FIX_NO_CHANGES pr=42 head={JUDGED} blockers=1 outcome=retry stage=fix_pass marker=posted" in run["result"].stdout


def test_fail_escalates_when_the_budget_is_reached(tmp_path: Path) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_fail fix_pass", RETRY_COUNT="1")
	assert run["outputs"]["judge_skip_reason"] == "fix_no_changes_exhausted"
	assert "outcome=escalate" in run["result"].stdout
	assert "ai:needs-human" in run["posts"][0]


def test_fail_logs_unclassified_summary(tmp_path: Path) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_fail fix_pass", RB_REMAINING="Something is still wrong")
	assert "blockers=0 outcome=retry stage=fix_pass marker=posted reason=unclassified" in run["result"].stdout


def test_failed_marker_post_still_fails_the_gate(tmp_path: Path) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_fail fix_pass", FAKE_POST_FAIL="1")
	assert run["result"].returncode == 0, run["result"].stderr
	assert "outcome=escalate stage=fix_pass marker=failed" in run["result"].stdout
	assert run["calls"] == [f"status o/r {JUDGED} failure judge fix produced no changes"]
	assert run["outputs"]["judge_action"] == "fix_failed"
	# No durable marker means the round can never count against the budget.
	assert run["outputs"]["judge_skip_reason"] == "fix_no_changes_exhausted"


def test_fail_escalates_when_the_budget_could_not_read_markers(tmp_path: Path) -> None:
	tail = "rb_judge_fix_no_change_budget_apply\nrb_judge_fix_no_change_fail fix_pass\n"
	run = _run(tmp_path, tail, comments=[_marker_comment()], RB_JUDGE_COMMENTS_INCOMPLETE="true")
	assert "source=commits_only" in run["result"].stdout
	assert "outcome=escalate stage=fix_pass marker=posted" in run["result"].stdout
	assert run["outputs"]["judge_skip_reason"] == "fix_no_changes_exhausted"


def test_terminal_stage_escalates_without_a_new_marker(tmp_path: Path) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_fail terminal", RETRY_COUNT="2", IS_FINAL="true")
	assert run["posts"] == []
	assert run["outputs"]["judge_skip_reason"] == "fix_no_changes_exhausted"
	assert "outcome=escalate stage=terminal marker=existing" in run["result"].stdout


# ---------------------------------------------------------------------------
# Both no-change sites, run inside a loop like the fix) branch
# ---------------------------------------------------------------------------


def _site(message: str) -> str:
	text = _text()
	end = text.index(f'echo "{message}"\n')
	start = text.rindex('rb_fix_no_change_decision="$(rb_judge_fix_no_change_decide', 0, end)
	return text[start:end]


# The retry drops untracked files, so the loop runs in a scratch repo, never the checkout.
LOOP = ('cd "${{RUNTIME_DIR}}" && git init -q . && git -c user.email=t@t.invalid -c user.name=t commit -q --allow-empty -m init'
	' && RB_FIX_UNTRACKED_BASELINE_FILE="${{RUNTIME_DIR}}/baseline" && : > "${{RB_FIX_UNTRACKED_BASELINE_FILE}}"'
	' && RB_FIX_TRACKED_BASELINE_FILE="${{RUNTIME_DIR}}/tracked_baseline" && git diff --no-ext-diff --no-color --binary HEAD > "${{RB_FIX_TRACKED_BASELINE_FILE}}"\n'
	'rb_fix_pass_no=0\npasses=0\nwhile :; do\npasses=$((passes + 1))\n{site}\necho MERGE_PATH\nbreak\ndone\necho "PASSES=${{passes}}"\n')


@pytest.mark.parametrize("message", SITES)
def test_no_change_site_retries_then_records_fix_failed(tmp_path: Path, message: str) -> None:
	run = _run(tmp_path, LOOP.format(site=_site(message)))
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "PASSES") == "2"
	assert "MERGE_PATH" not in run["result"].stdout
	assert f"RB_JUDGE_FIX_NO_CHANGE_RETRY pr=42 head={JUDGED} attempt=1 of=1 blockers=1" in run["result"].stdout
	assert run["outputs"]["judge_action"] == "fix_failed"
	assert not any("success" in call for call in run["calls"])
	assert len(run["posts"]) == 1


@pytest.mark.parametrize("message", SITES)
def test_no_change_site_with_only_nits_merges_as_today(tmp_path: Path, message: str) -> None:
	run = _run(tmp_path, LOOP.format(site=_site(message)), RB_REMAINING="NIT: wording")
	assert _stdout_value(run, "PASSES") == "1"
	assert "MERGE_PATH" in run["result"].stdout
	assert run["posts"] == [] and run["output_lines"] == []


def test_no_change_sites_keep_the_security_hold_first_and_precede_any_success() -> None:
	text = _text()
	for message in SITES:
		echo = text.index(f'echo "{message}"')
		decide = text.rindex('rb_judge_fix_no_change_decide "${rb_fix_pass_no}"', 0, echo)
		hold = text.rindex('rb_security_block_hold "${RB_JUDGED_HEAD_SHA}" "${ISSUE_NUMBERS}" fix_no_changes', 0, echo)
		assert hold < decide < echo
		success = text.index('review_head_gate_post_status "${REPOSITORY}" "${RB_JUDGED_HEAD_SHA}" success', echo)
		assert decide < success
	assert text.count('rb_security_block_hold "${RB_JUDGED_HEAD_SHA}" "${ISSUE_NUMBERS}" fix_no_changes') == 2


def test_fix_with_changes_path_is_unchanged_and_inside_the_loop() -> None:
	text = _text()
	block = text.split("  fix)\n", 1)[1].split("  merge_with_followup)", 1)[0]
	assert block.count('git commit -m "[judge-fix] address review-blocked issues') == 1
	loop = block.index("      while :; do\n")
	prompt = block.index('RB_FIX_PROMPT="${RUNTIME_DIR}/rb_fix_prompt.txt"')
	porcelain = block.index('elif [ -n "$(git status --porcelain)" ]; then')
	commit = block.index('git commit -m "[judge-fix]')
	decide = block.index("rb_judge_fix_no_change_decide")
	end = block.index("      break\n      done\n")
	assert loop < prompt < porcelain < commit < decide < end
	assert 'echo "judge_action=fix" >> "$GITHUB_OUTPUT"' in block


def test_retry_section_embeds_targets_as_untrusted_data() -> None:
	block = _text().split("  fix)\n", 1)[1].split("  merge_with_followup)", 1)[0]
	section = block.split('if [ "${rb_fix_pass_no}" -gt 0 ]; then', 1)[1].split("        fi\n", 1)[0]
	assert "=== PREVIOUS FIX PASS MADE NO CHANGES ===" in section
	assert 'emit_review_rb_untrusted_file "REMAINING BLOCKING ISSUES" "${RB_FIX_NO_CHANGE_TARGETS_FILE}" 8000' in section
	assert block.index(section) < block.index('} > "${RB_FIX_PROMPT}"')


def test_retry_targets_list_only_the_blocking_lines(tmp_path: Path) -> None:
	summary = "NIT: wording\nNIT: high-level wording\nSEVERITY: BLOCKER: missing stub\nHIGH: broken import"
	run = _run(tmp_path, "rb_judge_fix_no_change_targets", RB_REMAINING=summary)
	assert run["result"].stdout.splitlines() == ["SEVERITY: BLOCKER: missing stub", "HIGH: broken import"]


def test_retry_targets_keep_a_blocker_sharing_a_line_with_a_nit(tmp_path: Path) -> None:
	summary = "NIT: rename variable; BLOCKER: tests fail with NameError\n- LOW: typo. HIGH: broken import"
	run = _run(tmp_path, "rb_judge_fix_no_change_targets", RB_REMAINING=summary)
	assert run["result"].stdout.splitlines() == ["BLOCKER: tests fail with NameError", "- LOW: typo. HIGH: broken import"]


@pytest.mark.parametrize("summary", ["", "  \n"])
def test_retry_targets_point_at_the_judge_context_for_an_empty_summary(tmp_path: Path, summary: str) -> None:
	run = _run(tmp_path, "rb_judge_fix_no_change_targets", RB_REMAINING=summary)
	assert "Re-check the blocking findings in the judge context above" in run["result"].stdout


def test_retry_drops_untracked_files_the_previous_pass_created(tmp_path: Path) -> None:
	work = tmp_path / "work"
	work.mkdir()
	runtime = work / "runtime"
	runtime.mkdir()
	tail = (
		f'cd "{work}"\ngit init -q . && git config user.email t@t.invalid && git config user.name t\n'
		'echo a > tracked.py && git add tracked.py && git commit -qm init\n'
		'echo ctx > agents.md\n'
		'base="${RUNTIME_DIR}/baseline"; git ls-files --others --exclude-standard -z > "${base}"\n'
		'mkdir -p pkg && echo h > pkg/helper.py && echo "x y" > "new file.txt"\n'
		'if rb_judge_fix_no_change_drop_new_untracked "${base}"; then echo DROP=ok; else echo DROP=failed; fi\n'
		'if rb_judge_fix_no_change_drop_new_untracked ""; then echo EMPTY=ok; else echo EMPTY=failed; fi\n'
	)
	run = _run(tmp_path, tail, RUNTIME_DIR=str(runtime))
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "DROP") == "ok"
	assert _stdout_value(run, "EMPTY") == "failed"
	assert not (work / "pkg" / "helper.py").exists()
	assert not (work / "new file.txt").exists()
	assert (work / "agents.md").read_text(encoding="utf-8") == "ctx\n"
	assert (work / "tracked.py").exists()
	text = _text()
	drop = text.index('if ! rb_judge_fix_no_change_drop_new_untracked "${RB_FIX_UNTRACKED_BASELINE_FILE:-}"; then')
	# The cleanup copy is restored first, so files the pass created inside a restored artifact are dropped too.
	restore = text.index("if ! rb_judge_fix_no_change_restore_cleanup; then")
	tracked = text.index('if ! rb_judge_fix_no_change_tracked_unchanged "${RB_FIX_TRACKED_BASELINE_FILE:-}"; then')
	assert restore < drop < tracked < text.index('echo "Judge staged no effective changes. Treating as merge."')
	assert text.index('RB_FIX_UNTRACKED_BASELINE_FILE="${RUNTIME_DIR}/rb_fix_untracked_baseline.txt"') < text.index("      while :; do\n")


def test_retry_refuses_to_build_on_uncommittable_tracked_edits(tmp_path: Path) -> None:
	"""A pass-1 edit to a tracked path the commit step excludes (consumer `scripts/`) stops the retry."""
	work = tmp_path / "work"
	work.mkdir()
	runtime = work / "runtime"
	runtime.mkdir()
	tail = (
		f'cd "{work}"\ngit init -q . && git config user.email t@t.invalid && git config user.name t\n'
		'mkdir -p scripts && echo a > scripts/helper.py && echo b > caller.py && git add . && git commit -qm init\n'
		'echo staged > caller.py\n'
		'base="${RUNTIME_DIR}/tracked"; git diff --no-ext-diff --no-color --binary HEAD > "${base}"\n'
		'if rb_judge_fix_no_change_tracked_unchanged "${base}"; then echo SAME=ok; else echo SAME=changed; fi\n'
		'echo "def new_helper(): pass" >> scripts/helper.py\n'
		'if rb_judge_fix_no_change_tracked_unchanged "${base}"; then echo EDITED=ok; else echo EDITED=changed; fi\n'
		'if rb_judge_fix_no_change_tracked_unchanged ""; then echo EMPTY=ok; else echo EMPTY=changed; fi\n'
	)
	run = _run(tmp_path, tail, RUNTIME_DIR=str(runtime))
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "SAME") == "ok"
	assert _stdout_value(run, "EDITED") == "changed"
	assert _stdout_value(run, "EMPTY") == "changed"
	assert "scripts/helper.py" in run["result"].stdout
	text = _text()
	assert text.index('RB_FIX_TRACKED_BASELINE_FILE="${RUNTIME_DIR}/rb_fix_tracked_baseline.diff"') < text.index("      while :; do\n")


def test_tracked_check_ignores_the_restored_static_context(tmp_path: Path) -> None:
	"""A tracked pre_assembled_static.txt overwritten by the workflow and restored by cleanup is not a fix-pass edit."""
	work = tmp_path / "work"
	work.mkdir()
	runtime = work / "runtime"
	runtime.mkdir()
	tail = (
		f'cd "{work}"\ngit init -q . && git config user.email t@t.invalid && git config user.name t\n'
		'echo head > pre_assembled_static.txt && echo a > a.py && echo b > b.py && git add . && git commit -qm init\n'
		'echo generated > pre_assembled_static.txt && echo staged > a.py\n'
		'base="${RUNTIME_DIR}/tracked"; git diff --no-ext-diff --no-color --binary HEAD "${RB_FIX_TRACKED_DIFF_PATHSPEC[@]}" > "${base}"\n'
		'git restore --source=HEAD --worktree -- pre_assembled_static.txt\n'
		'if rb_judge_fix_no_change_tracked_unchanged "${base}"; then echo RESTORED=ok; else echo RESTORED=changed; fi\n'
		'echo edited >> b.py\n'
		'if rb_judge_fix_no_change_tracked_unchanged "${base}"; then echo EDITED=ok; else echo EDITED=changed; fi\n'
	)
	run = _run(tmp_path, tail, RUNTIME_DIR=str(runtime))
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "RESTORED") == "ok"
	assert _stdout_value(run, "EDITED") == "changed"
	warning = [line for line in run["result"].stdout.splitlines() if "never commits:" in line]
	# Only the path the pass changed is named, not the baseline's a.py.
	assert warning and "b.py" in warning[-1] and "a.py" not in warning[-1]
	assert 'HEAD "${RB_FIX_TRACKED_DIFF_PATHSPEC[@]}" > "${RB_FIX_TRACKED_BASELINE_FILE}"' in _text()


def test_drop_reports_how_many_files_it_removed(tmp_path: Path) -> None:
	work = tmp_path / "work"
	work.mkdir()
	tail = (
		f'cd "{work}"\ngit init -q . && mkdir -p rt && : > rt/base\n'
		'rb_judge_fix_no_change_drop_new_untracked rt/base; echo "NONE=${RB_FIX_NO_CHANGE_DROPPED_COUNT}"\n'
		'echo n > new.txt; rb_judge_fix_no_change_drop_new_untracked rt/base; echo "ONE=${RB_FIX_NO_CHANGE_DROPPED_COUNT}"\n'
	)
	run = _run(tmp_path, tail, RUNTIME_DIR="./rt")
	assert _stdout_value(run, "NONE") == "0"
	assert _stdout_value(run, "ONE") == "1"
	assert '[ "${RB_FIX_NO_CHANGE_DROPPED_COUNT:-0}" = "0" ] || rb_fix_untracked_dropped=true' in _text()


def test_failed_cleanup_backup_refuses_the_retry(tmp_path: Path) -> None:
	work = tmp_path / "work"
	work.mkdir()
	tail = (
		f'cd "{work}"\necho ctx > agents.md\n'
		'RB_FIX_CLEANUP_BACKUP_DIR="${RUNTIME_DIR}/rb_fix_cleanup_backup"; mkdir -p "${RB_FIX_CLEANUP_BACKUP_DIR}"\n'
		'cp() { return 1; }; rb_judge_fix_no_change_backup_artifact agents.md; unset -f cp\n'
		'echo "LATCH=${RB_FIX_CLEANUP_BACKUP_FAILED}"\n'
		'if rb_judge_fix_no_change_restore_cleanup; then echo RESTORE=ok; else echo RESTORE=failed; fi\n'
		'echo "AFTER=${RB_FIX_CLEANUP_BACKUP_FAILED}"\n'
		'RB_FIX_CLEANUP_BACKUP_FAILED=true; RB_FIX_CLEANUP_BACKUP_DIR=""\n'
		'if rb_judge_fix_no_change_restore_cleanup; then echo NODIR=ok; else echo NODIR=failed; fi\n'
	)
	run = _run(tmp_path, tail)
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "LATCH") == "true"
	assert _stdout_value(run, "RESTORE") == "failed"
	assert _stdout_value(run, "AFTER") == "false"
	assert _stdout_value(run, "NODIR") == "failed"
	assert "Could not back up staged context file agents.md" in run["result"].stdout


def test_capacity_wait_in_a_retry_pass_records_the_round() -> None:
	block = _text().split("  fix)\n", 1)[1].split("  merge_with_followup)", 1)[0]
	capacity = block.index('if [ "${rb_fix_claude_rc}" -eq 80 ]; then')
	record = block.index("rb_judge_fix_no_change_fail fix_pass", capacity)
	exit_1 = block.index("exit 1", capacity)
	assert capacity < block.index('if [ "${rb_fix_pass_no:-0}" -gt 0 ]; then', capacity) < record < exit_1


def test_drop_keeps_files_under_a_relative_runtime_dir(tmp_path: Path) -> None:
	work = tmp_path / "work"
	work.mkdir()
	tail = (
		f'cd "{work}"\ngit init -q . && mkdir -p rt && : > rt/base\n'
		'echo r > rt/state.txt && echo n > new.txt\n'
		'if rb_judge_fix_no_change_drop_new_untracked rt/base; then echo DROP=ok; else echo DROP=failed; fi\n'
	)
	run = _run(tmp_path, tail, RUNTIME_DIR="./rt")
	assert _stdout_value(run, "DROP") == "ok"
	assert (work / "rt" / "state.txt").exists()
	assert not (work / "new.txt").exists()


def test_failed_cleanup_restore_records_fix_failed(tmp_path: Path) -> None:
	tail = (
		'RB_FIX_CLEANUP_BACKUP_DIR="${RUNTIME_DIR}/rb_fix_cleanup_backup"; mkdir -p "${RB_FIX_CLEANUP_BACKUP_DIR}"\n'
		'cp() { return 1; }\n'
		'if rb_judge_fix_no_change_restore_cleanup; then echo RESTORE=ok; else echo RESTORE=failed; fi\n'
		'echo "BACKUP=${RB_FIX_CLEANUP_BACKUP_DIR}"\n'
	)
	run = _run(tmp_path, tail)
	assert run["result"].returncode == 0, run["result"].stderr
	assert _stdout_value(run, "RESTORE") == "failed"
	assert _stdout_value(run, "BACKUP") == ""
	text = _text()
	site = text.index("if ! rb_judge_fix_no_change_restore_cleanup; then\n              rb_judge_fix_no_change_fail fix_pass\n              break\n")
	assert site < text.index('echo "Judge staged no effective changes. Treating as merge."')


# ---------------------------------------------------------------------------
# Marker scan and retry budget
# ---------------------------------------------------------------------------


SCAN = 'echo "SCAN=$(rb_judge_fix_no_change_scan "${LOGIN_ARG:-}")"'


def test_scan_counts_only_trusted_markers_for_this_pr(tmp_path: Path) -> None:
	comments = [
		_marker_comment(),
		_marker_comment(author="github-actions"),
		_marker_comment(head=OTHER, author="app/github-actions"),
		_marker_comment(author="pr-author"),
		_marker_comment(pr="43"),
		{"author": "github-actions[bot]", "body": "<!-- ai:rb-judge-fix-no-change:v1 pr=42 head=abc -->"},
		{"author": "github-actions[bot]", "body": f"quoted {MARKER.format(head=JUDGED)} then more text"},
	]
	run = _run(tmp_path, SCAN, comments=comments)
	assert _stdout_value(run, "SCAN") == "trusted=3 head_trusted=2 unverified=1"
	run = _run(tmp_path, SCAN, comments=comments, LOGIN_ARG="pr-author")
	assert _stdout_value(run, "SCAN") == "trusted=4 head_trusted=3 unverified=0"


def test_scan_ignores_an_assessment_that_quotes_the_marker(tmp_path: Path) -> None:
	assessment = {"author": "github-actions[bot]", "created_at": "2026-11-30T11:37:30Z",
		"body": "## Review-Blocked Judge Decision\n\n**Remaining issues:** " + MARKER.format(head=JUDGED)}
	run = _run(tmp_path, SCAN, comments=[assessment, _marker_comment(head=OTHER)])
	assert _stdout_value(run, "SCAN") == "trusted=1 head_trusted=0 unverified=0"


def test_failed_retry_pass_records_the_no_change_round() -> None:
	block = _text().split("  fix)\n", 1)[1].split("  merge_with_followup)", 1)[0]
	guard = block.index('if [ "${rb_fix_pass_no:-0}" -gt 0 ] && { [ "${rb_fix_rc}" -ne 0 ]')
	record = block.index("rb_judge_fix_no_change_fail fix_pass", guard)
	skip = block.index('echo "judge_action=skip" >> "$GITHUB_OUTPUT"', guard)
	stall = block.index('elif codex_stall_guard_kill_detected "${rb_fix_rc}" "${rb_fix_stall_state}"; then', guard)
	assert guard < record < skip < stall
	assert "codex_stall_guard_kill_detected" in block[guard:record]


BUDGET = 'rb_judge_fix_no_change_budget_apply\necho "RC=${RETRY_COUNT} FINAL=${IS_FINAL} MARKERS=${RB_FIX_NO_CHANGE_MARKERS}"\n'


def test_commit_plus_marker_reaches_the_cap(tmp_path: Path) -> None:
	run = _run(tmp_path, BUDGET, comments=[_marker_comment(head=OTHER)], RETRY_COUNT="1")
	assert _stdout_value(run, "RC") == "2 FINAL=true MARKERS=1"
	assert "RB_JUDGE_FIX_NO_CHANGE_BUDGET pr=42 commits=1 markers=1 effective=2 max=2 source=comments" in run["result"].stdout
	assert "Judge retries exhausted (2/2)" in run["result"].stdout


def test_login_marker_counts_after_one_user_lookup(tmp_path: Path) -> None:
	comments = [_marker_comment(author="workflow-pat-user")]
	run = _run(tmp_path, BUDGET + 'echo "LOGIN=${RB_JUDGE_FIX_NO_CHANGE_LOGIN}"', comments=comments, FAKE_LOGIN="workflow-pat-user")
	assert _stdout_value(run, "RC") == "1 FINAL=false MARKERS=1"
	assert _stdout_value(run, "LOGIN") == "workflow-pat-user"
	assert [call[:2] for call in run["gh_calls"]] == [["api", "user"]]
	run = _run(tmp_path, BUDGET, comments=comments, FAKE_LOGIN="someone-else")
	assert _stdout_value(run, "RC") == "0 FINAL=false MARKERS=0"


def test_failed_login_lookup_fails_closed(tmp_path: Path) -> None:
	"""A PAT-authored marker that cannot be authenticated is not silently dropped."""
	comments = [_marker_comment(author="workflow-pat-user")]
	run = _run(tmp_path, BUDGET, comments=comments, FAKE_LOGIN="")
	assert _stdout_value(run, "RC") == "0 FINAL=false MARKERS=0"
	assert "source=commits_only" in run["result"].stdout
	run = _run(tmp_path, TERMINAL, comments=comments, FAKE_LOGIN="", IS_FINAL="true", RETRY_COUNT="2")
	assert _stdout_value(run, "HOLD") == "true"
	# The failed lookup is latched: a second scan in the same run makes no new GET /user.
	run = _run(tmp_path, BUDGET + TERMINAL, comments=comments, FAKE_LOGIN="", IS_FINAL="true", RETRY_COUNT="2")
	assert _stdout_value(run, "HOLD") == "true"
	assert [call[:2] for call in run["gh_calls"]] == [["api", "user"]]


def test_bot_markers_need_no_user_lookup(tmp_path: Path) -> None:
	run = _run(tmp_path, BUDGET, comments=[_marker_comment()])
	assert _stdout_value(run, "RC") == "1 FINAL=false MARKERS=1"
	assert run["gh_calls"] == []


def test_incomplete_comments_fall_back_to_commits(tmp_path: Path) -> None:
	run = _run(tmp_path, BUDGET, comments=[_marker_comment()], RETRY_COUNT="1", RB_JUDGE_COMMENTS_INCOMPLETE="true")
	assert _stdout_value(run, "RC") == "1 FINAL=false MARKERS=0"
	assert "source=commits_only" in run["result"].stdout


def test_security_mode_keeps_the_commit_count(tmp_path: Path) -> None:
	run = _run(tmp_path, BUDGET, comments=[_marker_comment()], RETRY_COUNT="1", RB_SECURITY_MODE="true")
	assert _stdout_value(run, "RC") == "1 FINAL=false MARKERS=0"
	assert "source=security_mode" in run["result"].stdout


def test_budget_is_applied_before_the_first_later_is_final_use() -> None:
	text = _text()
	head = text.index('RB_JUDGED_HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || echo "")"')
	apply = text.index("\nrb_judge_fix_no_change_budget_apply\n")
	security = text.index('if [ "${RB_SECURITY_MODE:-false}" = "true" ] && [ "${PR_ALREADY_MERGED:-false}" != "true" ] && [ "${IS_FINAL}" = "true" ]')
	assert text.index(END) < text.index('RETRY_COUNT="${JUDGE_FIX_COUNT:-0}"')
	assert head < apply < security
	assert 'RB_JUDGE_RED_CHECK_PIPELINE_LOGIN="${RB_JUDGE_FIX_NO_CHANGE_LOGIN:-}"' in text


# ---------------------------------------------------------------------------
# Terminal guard
# ---------------------------------------------------------------------------


TERMINAL = 'rb_judge_fix_no_change_terminal_check\necho "HOLD=${RB_FIX_NO_CHANGE_TERMINAL_HOLD}"\n'


def test_terminal_fix_on_a_failed_head_is_held(tmp_path: Path) -> None:
	run = _run(tmp_path, TERMINAL, comments=[_marker_comment()], IS_FINAL="true", RETRY_COUNT="2")
	assert _stdout_value(run, "HOLD") == "true"


@pytest.mark.parametrize("overrides", [
	{"IS_FINAL": "false"},
	{"RB_ACTION": "merge"},
	{"RB_REMAINING": "NIT: wording"},
	{"RB_SECURITY_MODE": "true"},
	{"RB_SECURITY_FORCED_FIX": "true"},
])
def test_terminal_guard_keeps_todays_behaviour_otherwise(tmp_path: Path, overrides: dict) -> None:
	env = {"IS_FINAL": "true", "RETRY_COUNT": "2", **overrides}
	run = _run(tmp_path, TERMINAL, comments=[_marker_comment()], **env)
	assert _stdout_value(run, "HOLD") == "false"
	run = _run(tmp_path, TERMINAL, comments=[], IS_FINAL="true", RETRY_COUNT="2")
	assert _stdout_value(run, "HOLD") == "false"


def test_terminal_guard_holds_for_a_marker_on_another_head(tmp_path: Path) -> None:
	"""The budget counts every head's markers, so the guard must too."""
	run = _run(tmp_path, TERMINAL, comments=[_marker_comment(head=OTHER)], IS_FINAL="true", RETRY_COUNT="2")
	assert _stdout_value(run, "HOLD") == "true"


def test_terminal_guard_fails_closed_when_markers_cannot_be_scanned(tmp_path: Path) -> None:
	run = _run(tmp_path, TERMINAL, IS_FINAL="true", RETRY_COUNT="2", PR_COMMENTS="not json")
	assert _stdout_value(run, "HOLD") == "true"
	run = _run(tmp_path, TERMINAL, IS_FINAL="true", RETRY_COUNT="2", PR_COMMENTS="not json", RB_JUDGE_COMMENTS_INCOMPLETE="true")
	assert _stdout_value(run, "HOLD") == "false"


def test_cleanup_backup_is_restored_before_a_retry_pass(tmp_path: Path) -> None:
	work = tmp_path / "work"
	work.mkdir()
	tail = (
		f'cd "{work}"\nmkdir -p scripts && echo ctx > agents.md && echo h > scripts/label_helpers.sh\n'
		'RB_FIX_CLEANUP_BACKUP_DIR="${RUNTIME_DIR}/rb_fix_cleanup_backup"; mkdir -p "${RB_FIX_CLEANUP_BACKUP_DIR}"\n'
		'for a in agents.md scripts/label_helpers.sh missing.md; do rb_judge_fix_no_change_backup_artifact "$a"; rm -rf -- "$a"; done\n'
		'rb_judge_fix_no_change_restore_cleanup\n'
		'echo "BACKUP=${RB_FIX_CLEANUP_BACKUP_DIR}"\n'
	)
	run = _run(tmp_path, tail)
	assert run["result"].returncode == 0, run["result"].stderr
	assert (work / "agents.md").read_text(encoding="utf-8") == "ctx\n"
	assert (work / "scripts" / "label_helpers.sh").read_text(encoding="utf-8") == "h\n"
	assert not (work / "missing.md").exists()
	assert _stdout_value(run, "BACKUP") == ""


def test_terminal_guard_precedes_the_terminal_merge() -> None:
	text = _text()
	assert 'fix) [ "${IS_FINAL}" = "true" ] && RB_MERGE_ACTION="true"' in text
	merge_action = text.index('fix) [ "${IS_FINAL}" = "true" ] && RB_MERGE_ACTION="true"')
	check = text.index("\nrb_judge_fix_no_change_terminal_check\n")
	override = text.index('if [ "${RB_FIX_NO_CHANGE_TERMINAL_HOLD:-false}" = "true" ]; then\n  RB_MERGE_ACTION="false"\n', merge_action)
	assert text.index('RB_SECURITY_FORCED_FIX="true"') < check < merge_action < override < text.index('if [ "${RB_MERGE_ACTION}" = "true" ] || [ "${RB_ACTION}" = "close_and_reissue" ]; then')
	block = text.split("  fix)\n", 1)[1].split("  merge_with_followup)", 1)[0]
	assert block.index("rb_judge_fix_no_change_fail terminal") < block.index("Judge returned 'fix' but retries exhausted")


# ---------------------------------------------------------------------------
# Workflow, comment step, docs
# ---------------------------------------------------------------------------


def test_workflow_passes_the_retry_switch_with_a_default() -> None:
	assert "RB_JUDGE_FIX_NO_CHANGE_RETRIES: ${{ vars.RB_JUDGE_FIX_NO_CHANGE_RETRIES || '1' }}" in WORKFLOW.read_text(encoding="utf-8")


def _comment_step(tmp_path: Path, reason: str) -> dict:
	run_dir = tmp_path / reason
	run_dir.mkdir()
	bin_dir = run_dir / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	support = run_dir / "support"
	support.mkdir()
	log = run_dir / "gh_calls.log"
	log.write_text("", encoding="utf-8")
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", SUPPORT_SCRIPTS_DIR=str(support), FAKE_GH_LOG=str(log),
		JUDGE_SKIP_REASON=reason, PR_NUMBER="42", AUTOFIX_STEP_REPOSITORY="o/r", AUTOFIX_STEP_RUN_ID="1",
		MAX_AUTOFIX_ITERATIONS="5", GITHUB_OUTPUT=str(run_dir / "out"))
	for key in ("AUTOFIX_ITERATION", "RB_JUDGE_STATUS", "AUTOFIX_FAILURE_HEAD_SHA"):
		env.pop(key, None)
	result = subprocess.run(["bash", str(COMMENT_STEP)], env=env, capture_output=True, text=True, timeout=60, check=False)
	return {"result": result, "calls": [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]}


def test_comment_step_hands_an_exhausted_no_change_fix_to_the_unblock_judge(tmp_path: Path) -> None:
	run = _comment_step(tmp_path, "fix_no_changes_exhausted")
	assert run["result"].returncode == 0, run["result"].stderr
	bodies = [arg for call in run["calls"] for arg in call if arg.startswith("body=")]
	assert bodies and "judge fix produced no changes" in bodies[0]
	assert ["api", "-X", "POST", "repos/o/r/issues/42/labels", "-f", "labels[]=ai:needs-human"] in run["calls"]
	assert "UNBLOCK_HANDOVER pr=42 stop=rb_judge reason=fix_no_changes_exhausted outcome=labelled" in run["result"].stdout


def test_comment_step_keeps_a_retryable_no_change_fix_unlabelled(tmp_path: Path) -> None:
	run = _comment_step(tmp_path, "fix_no_changes")
	assert run["result"].returncode == 0, run["result"].stderr
	bodies = [arg for call in run["calls"] for arg in call if arg.startswith("body=")]
	assert bodies and "Stall recovery re-runs the judge" in bodies[0]
	assert not any("labels[]=ai:needs-human" in call for call in run["calls"])
	assert "UNBLOCK_HANDOVER" not in run["result"].stdout


def test_docs_register_the_switch_and_log_prefixes() -> None:
	readme = README.read_text(encoding="utf-8")
	assert "| `RB_JUDGE_FIX_NO_CHANGE_RETRIES` | No | `1` |" in readme
	fragment = fragment_or_agents_text(REPO_ROOT / "agents.d" / "10738-rb-judge-fix-no-changes.md")
	for prefix in ("RB_JUDGE_FIX_NO_CHANGES", "RB_JUDGE_FIX_NO_CHANGE_RETRY", "RB_JUDGE_FIX_NO_CHANGE_BUDGET"):
		assert f"LOG_PREFIX.name={prefix}\n" in fragment
		assert f"{prefix} " in _text()
