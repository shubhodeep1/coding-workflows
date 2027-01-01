#!/usr/bin/env python3
"""Failing lint for the `## Activation Gates (human)` section in `docs/plans/*.md`.

Inputs (exactly one):
  --files <paths...>   lint the given plan files (paths reported as given).
  --base-ref <ref>     lint plans added or modified since <ref>, selected with
                       `git diff --no-renames --name-only -z --diff-filter=AM <ref>...HEAD --
                       'docs/plans/*.md'` run from the current directory (the
                       repository root), then filtered to `docs/plans/<name>.md`.

Output: `::error file=<path>,line=<n>::` / `::warning file=<path>,line=<n>::`
annotations on stdout, each carrying the log key PLAN_ACTIVATION_GATES_LINT,
followed by one summary line:
  PLAN_ACTIVATION_GATES_LINT outcome=<ok|warnings|errors> files=<n> errors=<n> warnings=<n>
With no files to check it prints `PLAN_ACTIVATION_GATES_LINT outcome=no_plans`.

Exit codes: 0 when clean or warnings only, 1 on any error (including a failed
`git diff`), 2 on argument misuse (argparse).

Unlike `scripts/lint_plan_decisions.py` (advisory, always exit 0), this lint
fails closed. It makes no GitHub API calls and no network calls; the only
subprocess is one local `git diff` in --base-ref mode. Plan text is untrusted:
annotation messages are escaped so a plan cannot inject workflow commands.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator, NamedTuple, TextIO


LOG_KEY = "PLAN_ACTIVATION_GATES_LINT"
ACTIVATION_GATES_HEADING_RE = re.compile(r"^\s{0,3}##[ \t]+Activation Gates \(human\)\s*$")
SECTION_HEADING_RE = re.compile(r"^\s{0,3}(?P<hashes>#{1,2})[ \t]+\S")
FENCED_CODE_BLOCK_RE = re.compile(r"^\s{0,3}(?P<fence>`{3,}|~{3,})")
PHASES_HEADING_RE = re.compile(
	r"^\s{0,3}##[ \t]+(?:Phases & Merge Strategy|Implementation Steps)\s*$"
)
TABLE_DELIMITER_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
EXPECTED_HEADER = (
	"Action",
	"Kind",
	"Name",
	"Read site",
	"Default when unset",
	"Behaviour when unset",
	"Verified by",
)
ALLOWED_KINDS = frozenset(
	{
		"secret",
		"repo-var",
		"env-var",
		"external-account",
		"do-mutation",
		"cf-mutation",
		"dns",
		"manual-qa",
		"stable-release",
		"other",
	}
)
HUMAN_WORDING_PATTERNS = tuple(
	re.compile(r"\b" + pattern + r"\b", re.IGNORECASE)
	for pattern in (
		r"operator (must|sets|runs|provides|creates)",
		r"manual(ly)? (QA|browser|verification|step)",
		r"human (pass|review|sign-?off|QA)",
		r"gh (secret|variable) set",
		r"provide (the )?(key|token|secret|credential)",
	)
)
PLAN_PATH_RE = re.compile(r"^docs/plans/[^/]+\.md$")
FIX_HINT = (
	"Fix: add `## Activation Gates (human)` with the 7-column table "
	"(| Action | Kind | Name | Read site | Default when unset | Behaviour when unset | Verified by |), "
	"or a single row whose Action is `None`."
)
GIT_DIFF_TIMEOUT_SECONDS = 60


class Finding(NamedTuple):
	path: Path
	line: int
	message: str


class GitDiffError(Exception):
	"""Raised when the base-ref plan selection cannot be computed."""


def _iter_unfenced_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
	"""Yield `(1-based line number, line)` for lines outside fenced code blocks.

	CommonMark rule: a fence closes only on a bare run of the opener's character
	that is at least as long, so an inner ``` inside a ```` example stays content.
	"""
	open_fence: str | None = None
	for index, line in enumerate(lines):
		fence_match = FENCED_CODE_BLOCK_RE.match(line)
		if open_fence is None:
			if fence_match:
				open_fence = fence_match.group("fence")
				continue
			yield index + 1, line
			continue
		if (
			fence_match
			and fence_match.group("fence")[0] == open_fence[0]
			and len(fence_match.group("fence")) >= len(open_fence)
			and line[fence_match.end():].strip() == ""
		):
			open_fence = None


def _split_table_cells(row: str) -> list[str]:
	stripped_row = row.strip()
	if stripped_row.startswith("|"):
		stripped_row = stripped_row[1:]
	if stripped_row.endswith("|") and not stripped_row.endswith("\\|"):
		stripped_row = stripped_row[:-1]
	return [cell.strip() for cell in CELL_SPLIT_RE.split(stripped_row)]


def _strip_cell(cell: str) -> str:
	return cell.strip().strip("`").strip()


def _cell_is_blank(cell: str) -> bool:
	return _strip_cell(cell) == ""


def _find_sections(
	lines: list[str], heading_re: re.Pattern[str]
) -> list[tuple[int, list[tuple[int, str]]]]:
	"""Return each unfenced heading match with its unfenced body lines."""
	sections: list[tuple[int, list[tuple[int, str]]]] = []
	current_body: list[tuple[int, str]] | None = None
	for line_number, line in _iter_unfenced_lines(lines):
		if heading_re.match(line):
			current_body = []
			sections.append((line_number, current_body))
			continue
		if SECTION_HEADING_RE.match(line):
			current_body = None
			continue
		if current_body is not None:
			current_body.append((line_number, line))
	return sections


def _lint_gates_section(
	plan_path: Path, heading_line: int, body: list[tuple[int, str]]
) -> list[Finding]:
	findings: list[Finding] = []
	header_index: int | None = None
	for index, (_line_number, line) in enumerate(body):
		if line.strip().startswith("|"):
			header_index = index
			break
	if header_index is None:
		return [
			Finding(plan_path, heading_line, f"`## Activation Gates (human)` has no table. {FIX_HINT}")
		]

	header_line_number, header_text = body[header_index]
	delimiter_ok = (
		header_index + 1 < len(body)
		and body[header_index + 1][0] == header_line_number + 1
		and TABLE_DELIMITER_RE.match(body[header_index + 1][1].strip()) is not None
		# GFM: a delimiter row whose cell count differs from the header is not a table.
		and len(_split_table_cells(body[header_index + 1][1])) == len(_split_table_cells(header_text))
	)
	if not delimiter_ok:
		return [
			Finding(
				plan_path,
				heading_line,
				f"`## Activation Gates (human)` table is missing its `|---|` delimiter row. {FIX_HINT}",
			)
		]

	rows: list[tuple[int, list[str]]] = []
	previous_line_number = body[header_index + 1][0]
	for line_number, line in body[header_index + 2 :]:
		if line_number != previous_line_number + 1 or not line.strip().startswith("|"):
			break
		rows.append((line_number, _split_table_cells(line)))
		previous_line_number = line_number
	# The section holds exactly one table: a later table line (after a blank or
	# prose line) would otherwise never be checked.
	for line_number, line in body[header_index + 2 + len(rows) :]:
		if line.strip().startswith("|"):
			findings.append(
				Finding(
					plan_path,
					line_number,
					f"`## Activation Gates (human)` must hold exactly one table; this table line follows it. {FIX_HINT}",
				)
			)
			break
	if not rows:
		# Keep the second-table finding collected above, if any.
		findings.append(
			Finding(
				plan_path,
				heading_line,
				f"`## Activation Gates (human)` table has no rows. {FIX_HINT}",
			)
		)
		return findings

	header_cells = tuple(_split_table_cells(header_text))
	if header_cells != EXPECTED_HEADER:
		findings.append(
			Finding(
				plan_path,
				header_line_number,
				"`## Activation Gates (human)` table header must be exactly the seven columns "
				+ " | ".join(EXPECTED_HEADER)
				+ f" (got {len(header_cells)}: " + " | ".join(header_cells) + f"). {FIX_HINT}",
			)
		)

	none_row_lines = [line_number for line_number, cells in rows if _strip_cell(cells[0]) == "None"]
	if none_row_lines and len(rows) > 1:
		findings.append(
			Finding(
				plan_path,
				none_row_lines[0],
				"a `None` row must be the only row of the `## Activation Gates (human)` table; "
				f"remove it or remove the other rows. {FIX_HINT}",
			)
		)

	allowed_kinds_rendered = ", ".join(sorted(ALLOWED_KINDS))
	for line_number, cells in rows:
		if _strip_cell(cells[0]) == "None":
			continue
		if len(cells) != len(EXPECTED_HEADER):
			findings.append(
				Finding(
					plan_path,
					line_number,
					f"`## Activation Gates (human)` row has {len(cells)} cells, expected {len(EXPECTED_HEADER)}. {FIX_HINT}",
				)
			)
			continue
		kind_value = _strip_cell(cells[1])
		if kind_value not in ALLOWED_KINDS:
			findings.append(
				Finding(
					plan_path,
					line_number,
					f"`Kind` value `{kind_value}` is not one of: {allowed_kinds_rendered}. {FIX_HINT}",
				)
			)
		if _cell_is_blank(cells[2]):
			findings.append(
				Finding(
					plan_path,
					line_number,
					f"`Name` is empty; name the secret, variable, account or resource. {FIX_HINT}",
				)
			)
	return findings


def lint_activation_gates(plan_path: Path, lines: list[str]) -> list[Finding]:
	"""Return error findings for the Activation Gates section(s) of a plan."""
	sections = _find_sections(lines, ACTIVATION_GATES_HEADING_RE)
	if not sections:
		return [Finding(plan_path, 1, f"missing `## Activation Gates (human)` section. {FIX_HINT}")]
	findings: list[Finding] = []
	for heading_line, body in sections:
		findings.extend(_lint_gates_section(plan_path, heading_line, body))
	return findings


def lint_human_wording(plan_path: Path, lines: list[str]) -> list[Finding]:
	"""Return warnings for human-action wording inside the phase sections."""
	findings: list[Finding] = []
	for _heading_line, body in _find_sections(lines, PHASES_HEADING_RE):
		for line_number, line in body:
			for pattern in HUMAN_WORDING_PATTERNS:
				match = pattern.search(line)
				if match is None:
					continue
				findings.append(
					Finding(
						plan_path,
						line_number,
						f"human-action wording `{match.group(0)}` in a phase section; "
						"move the human step into `## Activation Gates (human)`.",
					)
				)
				break
	return findings


def lint_file(plan_path: Path) -> tuple[list[Finding], list[Finding]]:
	"""Return `(errors, warnings)` for one plan file."""
	try:
		markdown_text = plan_path.read_text(encoding="utf-8", errors="replace")
	except Exception as exc:
		return [Finding(plan_path, 1, f"could not read plan file ({exc.__class__.__name__})")], []
	lines = markdown_text.splitlines()
	return lint_activation_gates(plan_path, lines), lint_human_wording(plan_path, lines)


def collect_changed_plans(base_ref: str) -> list[Path]:
	"""Return sorted `docs/plans/<name>.md` files added or modified since base_ref."""
	if not base_ref or base_ref.startswith("-"):
		raise GitDiffError("base ref is empty or option-like")
	try:
		completed = subprocess.run(
			[
				"git",
				"-c",
				"core.quotepath=off",
				"diff",
				"--no-renames",
				"--name-only",
				"-z",
				"--diff-filter=AM",
				f"{base_ref}...HEAD",
				"--",
				"docs/plans/*.md",
			],
			cwd=str(Path.cwd()),
			capture_output=True,
			encoding="utf-8",
			errors="surrogateescape",
			timeout=GIT_DIFF_TIMEOUT_SECONDS,
			check=False,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise GitDiffError(exc.__class__.__name__) from exc
	if completed.returncode != 0:
		raise GitDiffError(f"git diff exit {completed.returncode}")
	# `-z` output is NUL-separated and never C-quoted, so names with `"` or `\` survive.
	names = {name for name in completed.stdout.split("\0") if name}
	return [Path(name) for name in sorted(name for name in names if PLAN_PATH_RE.match(name))]


def _escape_data(value: str) -> str:
	return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(value: str) -> str:
	return _escape_data(value).replace(":", "%3A").replace(",", "%2C")


def _emit(kind: str, path: Path, line: int, message: str, stream: TextIO | None = None) -> None:
	output_stream = stream if stream is not None else sys.stdout
	print(
		f"::{kind} file={_escape_property(path.as_posix())},line={int(line)}::"
		f"{LOG_KEY} {_escape_data(message)}",
		file=output_stream,
	)


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Lint the `## Activation Gates (human)` section of plan files.")
	input_group = parser.add_mutually_exclusive_group(required=True)
	input_group.add_argument("--files", nargs="*", type=Path, help="Plan files to lint.")
	input_group.add_argument("--base-ref", help="Lint docs/plans/*.md added or modified since this ref.")
	args = parser.parse_args(argv)

	if args.base_ref is not None:
		try:
			plan_paths = collect_changed_plans(args.base_ref)
		except GitDiffError as exc:
			print(
				f"::error::{LOG_KEY} outcome=git_diff_failed base_ref={_escape_data(args.base_ref)} "
				f"reason={_escape_data(str(exc))}"
			)
			return 1
	else:
		plan_paths = list(args.files or [])

	if not plan_paths:
		print(f"{LOG_KEY} outcome=no_plans")
		return 0

	error_count = 0
	warning_count = 0
	for plan_path in plan_paths:
		errors, warnings = lint_file(plan_path)
		for finding in errors:
			_emit("error", finding.path, finding.line, finding.message)
		for finding in warnings:
			_emit("warning", finding.path, finding.line, finding.message)
		error_count += len(errors)
		warning_count += len(warnings)

	if error_count:
		outcome = "errors"
	elif warning_count:
		outcome = "warnings"
	else:
		outcome = "ok"
	print(
		f"{LOG_KEY} outcome={outcome} files={len(plan_paths)} errors={error_count} warnings={warning_count}"
	)
	return 1 if error_count else 0


if __name__ == "__main__":
	raise SystemExit(main())
