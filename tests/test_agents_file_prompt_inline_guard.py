"""Guard: no script or workflow pastes a whole agents file into a prompt (#12874).

The canonical agents.md is over 3 MB, more than a model accepts by itself.
Three callers (the judges, #11775; the heal implement route, #11177; and CI
failure triage, #12874) each broke the same way: a bare ``cat`` of the agents
file into a prompt, with no byte cap. This test scans the shell scripts and
workflows for ``cat`` lines whose argument names an agents file and fails on
any hit that is not on the explicit allowlist below. Each allowlisted caller
has its own fallback rule, named in its reason. Temporary index or trim
outputs (``*_index_tmp``, ``*_trim_tmp``, ``TRIAGE_CANONICAL_TRIM_FILE``) are
already bounded and are not counted.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SCAN_GLOBS = ("scripts/*.sh", ".github/workflows/*.yml", "workflow-templates/*.yml")

# `cat` followed by its arguments, up to a pipe, list operator or redirect.
CAT_COMMAND_RE = re.compile(r"(?:^|[\s;&|({])cat\s+(?P<args>[^|;&)>]*)")
AGENTS_ARGUMENT_RE = re.compile(r"agents[^\s\"'/]*\.md|AGENTS\.md|agents_file|AGENTS_FILE|agents_canonical|canonical_file", re.IGNORECASE)
# Only the known bounded temp-file names, never any name that merely contains "trim".
BOUNDED_TEMP_RE = re.compile(r"_index_tmp\b|_trim_tmp\b|TRIAGE_CANONICAL_TRIM_FILE")

# path -> {exact stripped line: reason}
ALLOWED_AGENTS_CAT_LINES: dict[str, dict[str, str]] = {
	"scripts/build_static_context.sh": {
		'cat "${agents_file}"': "fragment-render fallback of _static_context_cat_agents for the repo's own agents file (not the canonical file); implement indexes it by default and the implement prompt cap is the backstop",
		'cat "${canonical_file}"': "implement canonical inline after a failed index; a file over 262144 bytes is trimmed first and left out when that trim fails off the heal route (#12874), so this cat runs only for a smaller file or on the heal route after its #11177 trim failed",
		'cat "${RUNTIME_DIR}/agents_canonical.md"': "implement canonical inline; a canonical file over 262144 bytes is trimmed before it off the heal route (#12874) and to the #11177 budget on it, so this cat runs only for a smaller file or a failed trim",
	},
	"scripts/orchestrate_poll_process.sh": {
		'elif ! cat -- "${judge_render_agents_file}" > "${judge_render_tmp}" 2>/dev/null || [ ! -s "${judge_render_tmp}" ]; then': "copies the file to a render temp file, not into a prompt",
		'cat "${judge_agents_file}"': "judge inline fallback; files over 262144 bytes take the agents-trim branch (#12874)",
	},
	".github/workflows/orchestrate.yml": {
		'cat "${orchestrate_agents_file}"': "inline fallback; files over 262144 bytes take the agents-trim branch (#12874)",
	},
	".github/workflows/orchestrate_clarify_respond.yml": {
		'cat "${clarify_respond_agents_file}"': "inline fallback; files over 262144 bytes take the agents-trim branch (#12874)",
	},
	".github/workflows/claude-engine-smoke.yml": {
		"cat agents.md": "workflow_dispatch-only prompt-cache probe (never on a push or schedule), not a pipeline prompt; left unchanged by #12874",
	},
	"scripts/review_autofix_step_static_context.sh": {
		'cat "${SUPPORT_AGENTS_FILE}"': "index-first fallback; not one of #12874's listed callers and left unchanged by it, so this fallback still has no byte cap",
	},
	"scripts/validate_process.sh": {
		'cat "${VALIDATE_AGENTS_FILE}"': "index-first fallback; not one of #12874's listed callers and left unchanged by it, so this fallback still has no byte cap",
	},
}

# Callers whose inline branch is now bounded: the allowlisted cat line must sit
# after an agents-trim call with the 262144-byte cap in the same branch.
BOUNDED_INLINE_CALLERS = {
	".github/workflows/orchestrate.yml": 'cat "${orchestrate_agents_file}"',
	".github/workflows/orchestrate_clarify_respond.yml": 'cat "${clarify_respond_agents_file}"',
	"scripts/orchestrate_poll_process.sh": 'cat "${judge_agents_file}"',
}


def _scan_hits() -> dict[str, list[str]]:
	hits: dict[str, list[str]] = {}
	for pattern in SCAN_GLOBS:
		for path in sorted(REPO_ROOT.glob(pattern)):
			relative = path.relative_to(REPO_ROOT).as_posix()
			for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
				stripped = line.strip()
				if stripped.startswith("#"):
					continue
				for match in CAT_COMMAND_RE.finditer(line):
					arguments = match.group("args")
					if AGENTS_ARGUMENT_RE.search(arguments) and not BOUNDED_TEMP_RE.search(arguments):
						hits.setdefault(relative, []).append(stripped)
						break
	return hits


class AgentsFilePromptInlineGuardTests(unittest.TestCase):
	def test_scanner_flags_a_bare_cat_of_an_agents_file(self) -> None:
		for line in ('cat "${TRUSTED_SUPPORT_DIR}/agents_canonical.md"', 'cat "${canonical_file}"', "cat AGENTS.md", '  cat "${some_agents_file}"', "x=$(cat agents.md)"):
			self.assertTrue(
				any(AGENTS_ARGUMENT_RE.search(m.group("args")) for m in CAT_COMMAND_RE.finditer(line)),
				line,
			)
		for line in ('cat "${orchestrate_agents_index_tmp}"', 'cat "${TRIAGE_CANONICAL_TRIM_FILE}"', 'cat "${judge_trusted_tmp}"', 'cat "${judge_agents_trim_tmp}"'):
			matched = [m.group("args") for m in CAT_COMMAND_RE.finditer(line) if AGENTS_ARGUMENT_RE.search(m.group("args"))]
			self.assertFalse([args for args in matched if not BOUNDED_TEMP_RE.search(args)], line)
		# A name that merely contains "trim" is not exempt.
		line = 'cat "${trimmed_agents_file}"'
		matched = [m.group("args") for m in CAT_COMMAND_RE.finditer(line) if AGENTS_ARGUMENT_RE.search(m.group("args"))]
		self.assertTrue([args for args in matched if not BOUNDED_TEMP_RE.search(args)], line)

	def test_no_unlisted_agents_file_cat_reaches_a_prompt(self) -> None:
		hits = _scan_hits()
		unlisted = [
			f"{path}: {line}"
			for path, lines in hits.items()
			for line in lines
			if line not in ALLOWED_AGENTS_CAT_LINES.get(path, {})
		]
		self.assertEqual(
			unlisted, [],
			"An agents file is put into a prompt with a bare cat and no byte cap. Trim it with "
			"`build_static_context.sh agents-trim <out> <file> <max-bytes>` or index it instead (#12874).",
		)

	def test_allowlist_has_no_stale_entries(self) -> None:
		hits = _scan_hits()
		stale = [
			f"{path}: {line}"
			for path, entries in ALLOWED_AGENTS_CAT_LINES.items()
			for line in entries
			if line not in hits.get(path, [])
		]
		self.assertEqual(stale, [], "Allowlisted agents-file cat lines no longer exist; remove them from the allowlist.")

	def test_check_failure_triage_never_cats_an_agents_file(self) -> None:
		hits = _scan_hits()
		self.assertNotIn("scripts/check_failure_triage.sh", hits)
		self.assertNotIn("scripts/check_failure_triage.sh", ALLOWED_AGENTS_CAT_LINES)
		script = (REPO_ROOT / "scripts" / "check_failure_triage.sh").read_text(encoding="utf-8")
		self.assertIn("build_static_context.sh agents-trim", script)
		self.assertIn("triage_canonical_trim_max_bytes=262144", script)
		self.assertIn("triage_prompt_max_bytes=1500000", script)

	def test_bounded_callers_trim_before_the_inline_cat(self) -> None:
		for relative, cat_line in BOUNDED_INLINE_CALLERS.items():
			lines = [line.strip() for line in (REPO_ROOT / relative).read_text(encoding="utf-8").splitlines()]
			positions = [index for index, line in enumerate(lines) if line == cat_line]
			self.assertEqual(len(positions), 1, relative)
			branch = "\n".join(lines[max(0, positions[0] - 20):positions[0]])
			self.assertIn('echo "=== AGENTS.MD ==="', branch, relative)
			self.assertIn("agents-trim", branch, relative)
			self.assertIn("262144", branch, relative)
			self.assertIn("Static context agents file over 262144 bytes and trim unavailable; omitted.", branch, relative)


if __name__ == "__main__":
	unittest.main()
