#!/usr/bin/env python3
"""Issue #11846: no new `printf '%s\\n' "$x" | grep -q` in scripts or workflows.

Under `set -o pipefail`, `grep -q` exits at its first match while printf is
still writing later lines; printf gets SIGPIPE, fails, and pipefail turns the
match into "no match". The fix is a here-string: `grep -Fxq -- "$y" <<<"$x"`.

This is a ratchet: BASELINE records the racy lines each file still has. A file
may not go above its count (new racy lines fail), and a count higher than the
real one fails too, so the list can only shrink.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# printf '%s\n' "<one quoted word>" | grep <flags> with a quiet flag.
RACY = re.compile(r"""printf\s+(['"])%s\\n\1\s+"[^"]*"\s*\|\s*grep(\s+-[A-Za-z]+|\s+--)*?\s+-[A-Za-z]*q""")
# The same printf feeding a later quiet grep through other stages (tr, sed, head, grep -v).
# Only a single `|` is a pipe stage; `||` (logical or) is not.
RACY_MULTI = re.compile(r"""printf\s+(['"])%s\\n\1\s+"[^"]*"\s*\|(?!\|).*(?<!\|)\|\s*grep(\s+-[A-Za-z]+|\s+--)*?\s+-[A-Za-z]*q""")

# Racy lines left in files this issue did not convert. Lower a count when a
# line is converted; delete the entry at 0.
BASELINE: dict[str, int] = {}

# Entries checked as an upper bound only (path -> reason), for a file another
# open PR is known to convert, so whichever PR merges second stays green.
UPPER_BOUND_ONLY: dict[str, str] = {}

# Files #11846 converted; they stay at zero.
CONVERTED = (
	"scripts/pr_checks_lib.sh",
	"scripts/orchestrate_poll_process.sh",
	"scripts/review_merge_train.sh",
	"scripts/review_enable_auto_merge.sh",
	"scripts/review_rb_judge.sh",
	"scripts/gh_helpers.sh",
	"scripts/review_autofix_step_count_iterations.sh",
	# Real tracked script; some editor sandboxes hide it as a secret-like path. Keep it.
	"scripts/propagate_consumer_secrets.sh",
)


def _racy_lines(text: str) -> list[int]:
	lines = text.splitlines()

	def racy(index: int, line: str) -> bool:
		if RACY.search(line) or RACY_MULTI.search(line):
			return True
		# A pipe continued onto the next line (`... |` or `... \`) is racy too;
		# a next line that matches on its own is already counted there.
		nxt = lines[index + 1] if index + 1 < len(lines) else ""
		joined = line.rstrip().rstrip("\\") + " " + nxt
		return (
			line.rstrip().endswith(("|", "\\"))
			and not (RACY.search(nxt) or RACY_MULTI.search(nxt))
			and bool(RACY.search(joined) or RACY_MULTI.search(joined))
		)

	return [number for number, line in enumerate(lines, start=1) if not line.lstrip().startswith("#") and racy(number - 1, line)]


def _scanned() -> dict[str, list[int]]:
	paths = sorted([*ROOT.glob("scripts/*.sh"), *ROOT.glob(".github/workflows/*.yml")])
	return {p.relative_to(ROOT).as_posix(): _racy_lines(p.read_text(encoding="utf-8", errors="replace")) for p in paths}


def test_no_file_exceeds_its_recorded_count() -> None:
	over = []
	for path, lines in _scanned().items():
		allowed = BASELINE.get(path, 0)
		if len(lines) > allowed:
			over.append(f"{path}: {len(lines)} > {allowed} at lines {lines}")
	assert not over, (
		"New `printf '%s\\n' \"$x\" | grep -q` lines (SIGPIPE + pipefail can read a match as no match, #11846). "
		"Use a here-string instead, e.g. `grep -Fxq -- \"$y\" <<<\"$x\"`:\n" + "\n".join(over)
	)


def test_recorded_counts_are_not_stale() -> None:
	scanned = _scanned()
	stale = []
	for path, recorded in BASELINE.items():
		assert path in scanned, f"{path} is in BASELINE but no longer exists; remove its entry"
		actual = len(scanned[path])
		if path in UPPER_BOUND_ONLY:
			continue
		if actual != recorded:
			stale.append(f"{path}: recorded {recorded}, actual {actual}")
	assert not stale, "Lower these BASELINE counts to the actual number (delete entries at 0):\n" + "\n".join(stale)


def test_pattern_matches_racy_forms_only() -> None:
	racy = [
		"""if printf '%s\\n' "${x}" | grep -Fxq -- "${y}"; then""",
		"""printf '%s\\n' "${x}" | grep -qxF "${y}" """,
		"""|| printf '%s\\n' "${x}" | grep -q -e $'\\r' -e '^\\*'; then""",
		"""printf '%s\\n' "${x}" | grep -Eq -- "${p}" || rc=$?""",
		"""printf '%s\\n' "${x}" | grep -Fxiq -f <(printf '%s\\n' "${l}") 2>/dev/null""",
		"""&& ! printf "%s\\n" "$x" | grep -Fxq y""",
		"""if ! printf '%s\\n' "${b}" | tr -d '\\r' | sed 's/ *$//' | grep -Fqx -- "${m}"; then""",
		"""printf '%s\\n' "${x}" | grep -viE 'a' | grep -qiE "${r}"; then""",
	]
	for line in racy:
		assert _racy_lines(line) == [1], line
	assert _racy_lines("""printf '%s\\n' "${x}" |\n\tgrep -Fxq -- "${y}" """) == [1]
	assert _racy_lines("""printf '%s\\n' "${x}" \\\n\t| grep -qF "${y}" """) == [1]
	assert _racy_lines("""printf '%s\\n' "${x}" \\\n\t| tr -d '\\r' | grep -qF "${y}" """) == [1]
	safe = [
		"""if grep -Fxq -- "${y}" <<<"${x}"; then""",
		"""printf ',%s,' "${labels}" | grep -Fq ",ai:blocked," """,
		"""printf '%s\\n' "${x}" | grep -c .""",
		"""# printf '%s\\n' "${x}" | grep -Fxq -- "${y}" """,
		"""\t\t# printf '%s\\n' "${x}" | grep -q y""",
		"""if grep -Eq '^a' <<<"$(printf '%s\\n' "${x}" | tr ',' '\\n' | sed 's/ //')"; then""",
		"""if [ "$(printf '%s\\n' "${p}" | wc -l | tr -d ' ')" -gt 2 ] \\\n\t\t|| grep -q -e '^x' <<<"${p}"; then""",
	]
	for line in safe:
		assert _racy_lines(line) == [], line


def test_converted_files_are_not_in_baseline() -> None:
	scanned = _scanned()
	for path in CONVERTED:
		assert path not in BASELINE, path
		assert path in scanned, path
		assert scanned[path] == [], f"{path} has racy lines again at {scanned[path]}"


# The same race with `printf '%s'` (no newline) or an early-exiting `head`.
# Both files failed the final CI of PR #12295 this way (run 52174383176): a 404
# read as "lookup failed", and the shard judge ending with exit 141.
# The grep branch also allows, before the quiet flag, a quoted or bare option
# argument (`grep -e '404' -q`, `grep -e 404 -q`, `grep -m 1 -q`), an option
# with a number (`-m1`), and the long `--quiet` / `--silent` forms (#12309
# review). A bare word stops at `|`, `;`, `&` and `)`, so the match cannot run
# into a later command's `-q`.
EARLY_EXIT_PIPE = re.compile(
	r"""printf\s+(['"])%s(?:\\n)?\1\s+"[^"]*"\s*\|\s*(?:head\b|grep(\s+-[A-Za-z]+\d*|\s+--|\s+'[^']*'|\s+"[^"]*"|\s+[^\s|;&)'"-][^\s|;&)]*)*?\s+(?:-[A-Za-z]*q|--(?:quiet|silent)\b))"""
)


def test_404_and_shard_summary_reads_have_no_early_exit_pipe() -> None:
	assert EARLY_EXIT_PIPE.search("""if printf '%s' "${err}" | grep -Eq '404'; then""")
	assert EARLY_EXIT_PIPE.search("""printf '%s\\n' "${x}" | head -n 20 | paste -sd ',' -""")

	def early_exit(lines: list[str], index: int) -> bool:
		line = lines[index]
		if EARLY_EXIT_PIPE.search(line):
			return True
		# A pipe wrapped onto the next line (`... |` or `... \`), as in _racy_lines.
		nxt = lines[index + 1] if index + 1 < len(lines) else ""
		return line.rstrip().endswith(("|", "\\")) and not EARLY_EXIT_PIPE.search(nxt) and bool(EARLY_EXIT_PIPE.search(line.rstrip().rstrip("\\") + " " + nxt))

	assert early_exit(["""if printf '%s' "${err}" |""", """\tgrep -Eq '404|Not Found'; then"""], 0)
	assert early_exit(["""x="$(printf '%s\\n' "${x}" \\""", """\t| head -n 20)" """], 0)
	for path in ("scripts/resolve_integration_ref.sh", "scripts/ci_poll_shard_judge.sh"):
		lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
		found = [n for n, line in enumerate(lines, start=1) if not line.lstrip().startswith("#") and early_exit(lines, n - 1)]
		assert not found, f"{path}: use a here-string at lines {found}"


# Issue #12309: the same early-exit race in every script and workflow, not just
# the two files above (final CI of PR #12295, run 52174383176). A ratchet like
# BASELINE: these are the lines each file still has, either because the text is
# always one line (a title, a label name, a `head -n 1` result) or because the
# file was outside #12309's scope. Lower a count when a line is converted to a
# here-string; delete the entry at 0. A `printf '%s\n' ... | grep -q` line is
# owned by BASELINE above and is not counted here.
EARLY_EXIT_BASELINE: dict[str, int] = {
	".github/workflows/forward-merge-stable-to-main.yml": 2,
	".github/workflows/implement.yml": 3,
	".github/workflows/orchestrate.yml": 1,
	".github/workflows/orchestrate_clarify_respond.yml": 2,
	".github/workflows/plan.yml": 1,
	".github/workflows/review_autofix_sweep.yml": 1,
	".github/workflows/test-and-mark-stable.yml": 1,
	".github/workflows/workflow-log-analysis.yml": 1,
	"scripts/ai_engine_fallback_report.sh": 1,
	"scripts/auto_release_stable.sh": 1,
	"scripts/codex_thread_reuse.sh": 1,
	"scripts/forward_merge_main_sweep.sh": 1,
	"scripts/implement_step_run_codex_implementation.sh": 3,
	"scripts/orchestrate_poll_process.sh": 1,
	"scripts/pr_checks_lib.sh": 1,
	"scripts/promote_main_cycle.sh": 1,
	"scripts/review_apply_fixes.sh": 4,
	"scripts/review_autofix_step_evaluate_gate.sh": 5,
	"scripts/review_autofix_step_fingerprint_cap_check_run.sh": 1,
	"scripts/review_autofix_step_post_editor_summary.sh": 4,
	"scripts/review_collect_pr_metadata.sh": 1,
	"scripts/review_commit_changes.sh": 4,
	"scripts/review_final_ci_failed.sh": 1,
	"scripts/security_audit_upstream_report.sh": 1,
	"scripts/stable_e2e_step_verify_cancel_on_close.sh": 1,
	"scripts/unblock_judge.sh": 2,
	"scripts/workflow_failure_heal_autofix_report.sh": 2,
	"scripts/workflow_failure_heal_phase_report.sh": 2,
	"scripts/workflow_failure_heal_report.sh": 1,
}


def _early_exit_lines(text: str) -> list[int]:
	lines = text.splitlines()

	def early_exit(index: int, line: str) -> bool:
		if EARLY_EXIT_PIPE.search(line):
			return True
		# A pipe wrapped onto the next line (`... |` or `... \`), as in _racy_lines.
		nxt = lines[index + 1] if index + 1 < len(lines) else ""
		return (
			line.rstrip().endswith(("|", "\\"))
			and not EARLY_EXIT_PIPE.search(nxt)
			and bool(EARLY_EXIT_PIPE.search(line.rstrip().rstrip("\\") + " " + nxt))
		)

	racy = set(_racy_lines(text))
	return [
		number
		for number, line in enumerate(lines, start=1)
		if not line.lstrip().startswith("#") and early_exit(number - 1, line) and number not in racy
	]


def _scanned_early_exit() -> dict[str, list[int]]:
	paths = sorted([*ROOT.glob("scripts/*.sh"), *ROOT.glob(".github/workflows/*.yml")])
	return {p.relative_to(ROOT).as_posix(): _early_exit_lines(p.read_text(encoding="utf-8", errors="replace")) for p in paths}


def test_no_file_exceeds_its_early_exit_count() -> None:
	over = []
	for path, lines in _scanned_early_exit().items():
		allowed = EARLY_EXIT_BASELINE.get(path, 0)
		if len(lines) > allowed:
			over.append(f"{path}: {len(lines)} > {allowed} at lines {lines}")
	assert not over, (
		"New `printf ... \"$x\" | grep -q` or `printf ... \"$x\" | head` lines (#12309: SIGPIPE + pipefail can "
		"read a match as no match, or end the script with exit 141). Use a here-string instead, e.g. "
		"`grep -Eq ... <<<\"$x\"` or `head -n 1 <<<\"$x\"`:\n" + "\n".join(over)
	)


def test_early_exit_counts_are_not_stale() -> None:
	scanned = _scanned_early_exit()
	stale = []
	for path, recorded in EARLY_EXIT_BASELINE.items():
		assert path in scanned, f"{path} is in EARLY_EXIT_BASELINE but no longer exists; remove its entry"
		assert recorded > 0, f"{path}: delete EARLY_EXIT_BASELINE entries at 0"
		actual = len(scanned[path])
		if actual != recorded:
			stale.append(f"{path}: recorded {recorded}, actual {actual}")
	assert not stale, "Lower these EARLY_EXIT_BASELINE counts to the actual number (delete entries at 0):\n" + "\n".join(stale)


def test_early_exit_pattern_matches_both_forms_only() -> None:
	counted = [
		"""if printf '%s' "${e}" | grep -Eq '404'; then""",
		"""printf "%s" "${t}" | grep -Fq "[x]" """,
		"""y="$(printf '%s\\n' "${x}" | head -n 1)" """,
		"""printf '%s' "${x}" | head -c 10""",
		"""if printf '%s' "${e}" | grep -e '404' -q; then""",
		"""if printf '%s' "${e}" | grep -E "a|b" -q; then""",
		"""printf '%s' "${e}" | grep --quiet 'Not Found'""",
		"""if printf '%s' "${e}" | grep -e 404 -q; then""",
		"""printf '%s' "${e}" | grep -m1 -q 'x'""",
		"""printf '%s' "${e}" | grep -m 1 -q 'x'""",
		"""printf '%s' "${e}" | grep --silent 'Not Found'""",
	]
	for line in counted:
		assert _early_exit_lines(line) == [1], line
	assert _early_exit_lines("""if printf '%s' "${e}" |\n\tgrep -q 'Not Found'; then""") == [1]
	assert _early_exit_lines("""x="$(printf '%s\\n' "${x}" \\\n\t| head -n 20)" """) == [1]
	not_counted = [
		"""grep -Eq '404' <<<"${e}" """,
		"""head -n 1 <<<"${x}" """,
		"""printf '%s' "${x}" | grep -c .""",
		"""printf '%s' "${x}" | grep -e '404' -c""",
		"""printf '%s' "${x}" | grep -E 'a' | wc -l""",
		"""printf '%s' "${x}" | grep -c 404 >/dev/null 2>&1 && foo -q""",
		"""printf '%s' "${x}" | grep -c 404; bar -q""",
		"""# printf '%s' "${x}" | grep -q y""",
		"""\t\t# y="$(printf '%s\\n' "${x}" | head -n 1)" """,
		# Owned by the RACY / BASELINE ratchet, not counted twice.
		"""printf '%s\\n' "${x}" | grep -Fxq -- "${y}" """,
	]
	for line in not_counted:
		assert _early_exit_lines(line) == [], line
