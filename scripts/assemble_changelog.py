#!/usr/bin/env python3
"""Fold per-PR changelog fragments into CHANGELOG.md.

Why this exists
---------------
Newest-entry-first insertion into a single ``CHANGELOG.md`` means every
concurrently-open PR edits the same hunk at line 1, so git must conflict.
Each such conflict costs a full LLM run through
``scripts/review_conflict_resolve.sh``.  The fix is structural: agents write
one fragment file per PR under ``changelog.d/`` — two PRs never touch the
same path, so there is nothing to conflict — and this script folds those
fragments into ``CHANGELOG.md`` from automation that already runs.

Wiring (CLAUDE.md §18.A/§18.B — no operator action anywhere):
  * upstream, at release time —
    ``.github/workflows/mark-stable.yml`` and
    ``.github/workflows/test-and-mark-stable.yml`` (``release`` job).
  * consumer repos, on the existing sync —
    ``.github/workflows/update_workflows.yml`` (``update-wrappers`` job),
    which already commits and pushes to the consumer's default branch.

Both layouts are supported (CLAUDE.md §20)
------------------------------------------
Upstream uses Keep a Changelog (``## [Unreleased]`` with ``### Added`` /
``### Changed`` / ``### Fixed`` subsections).  Consumer repos such as
``shubhodeep1/tele-funtoken-msg-scoring`` use bare ``## YYYY-MM-DD`` date
headings, newest first, with no ``[Unreleased]`` and no subsections.  The
layout is auto-detected from the existing ``CHANGELOG.md`` — no repo-local
configuration, and no consumer has to convert its history.

Fragment format
---------------
``changelog.d/<issue-or-pr>-<slug>.md``.  An optional first line

    <!-- changelog: fixed -->

names the Keep a Changelog subsection (``added``, ``changed``,
``deprecated``, ``removed``, ``fixed``, ``security``; default ``added``).
The marker is ignored in date-heading repos, which have no subsections.
Everything after the marker is the entry body and is copied verbatim.

Guarantees
----------
* **Purely additive.**  Every edit is a line insertion; no existing line of
  ``CHANGELOG.md`` is ever removed or reflowed.
* **Idempotent.**  With no fragments present the file is left byte-for-byte
  unchanged and the exit code is 0.
* **Deterministic.**  Fragments are folded in filename sort order.

Subcommands
-----------
``assemble``       fold fragments into CHANGELOG.md and delete them.
``ensure-assets``  idempotently create ``changelog.d/.gitkeep`` and add the
                   managed ``CHANGELOG.md merge=union`` block to
                   ``.gitattributes``.  Used by the consumer sync step so the
                   mechanism reaches every repo in
                   ``.github/ai/consumer_repos.json``.
``carry``          replace an already-folded fragment body in CHANGELOG.md
                   with a newer version of that fragment
                   (``--carry-base`` / ``--carry-main``).  Used by
                   ``.github/workflows/forward-merge-stable-to-main.yml``
                   (issue #11137) when ``stable`` folded and deleted a
                   fragment that ``main`` edited afterwards.  Prints
                   ``carried`` and exits 0, or prints ``reason=<token>`` and
                   exits 2 when the folded body is not found exactly once.

Release notes (``assemble --notes-out PATH``)
---------------------------------------------
Optional, and passed only by the two upstream release workflows.  Writes the
bodies of exactly the fragments being folded to PATH (grouped under
``### <Category>`` in Keep a Changelog repos, a plain list in date-heading
repos) so the release step can publish them as the GitHub release body.  The
file is written under ``--dry-run`` too, is always (re)written — empty when no
usable fragment exists — and is capped at RELEASE_NOTES_CHAR_LIMIT
characters at whole-fragment boundaries, except that a first fragment longer
than the cap on its own is cut to the cap and marked
``...(truncated; see CHANGELOG.md)``.  Without the flag nothing about the
output changes, which keeps the consumer sync path byte-identical.

Exit codes
----------
0 — success (including the no-fragments no-op).
1 — unreadable/unwritable path, or a malformed argument.
2 — ``carry`` only: the fragment was not carried (``reason=<token>`` on stdout).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

FRAGMENTS_DIRNAME = "changelog.d"
CHANGELOG_FILENAME = "CHANGELOG.md"
GITATTRIBUTES_FILENAME = ".gitattributes"
GITKEEP_FILENAME = ".gitkeep"

# Files inside changelog.d/ that are scaffolding, not entries.
FRAGMENT_EXCLUDED_NAMES = frozenset({GITKEEP_FILENAME, "README.md"})

MANAGED_BLOCK_BEGIN = "# BEGIN coding-workflows changelog assets — managed by update_workflows.yml"
MANAGED_BLOCK_END = "# END coding-workflows changelog assets"
# Belt-and-braces backstop for any direct CHANGELOG.md edit that bypasses the
# fragment workflow. `union` is a git built-in merge driver, so no consumer
# needs a merge-driver definition in .git/config. It applies to real `git
# merge` invocations — including the merge replay in
# scripts/review_conflict_prepare.sh — not to GitHub's server-side mergeability
# estimate. It is a *textual* union with no idea what a changelog entry is: it
# keeps both sides' lines and orders them by merge order rather than intent,
# which is why fragments, not this, are the mechanism.
MANAGED_BLOCK_BODY = ("CHANGELOG.md merge=union",)

LAYOUT_KEEP_A_CHANGELOG = "keep-a-changelog"
LAYOUT_DATE_HEADINGS = "date-headings"

# Keep a Changelog canonical subsection order.
CATEGORY_ORDER = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
CATEGORY_BY_LOWER = {name.lower(): name for name in CATEGORY_ORDER}
DEFAULT_CATEGORY = "Added"

CATEGORY_MARKER = re.compile(r"^<!--\s*changelog:\s*([A-Za-z]+)\s*-->\s*$")
UNRELEASED_HEADING = re.compile(r"^##\s+\[unreleased\]", re.IGNORECASE)
BRACKET_H2 = re.compile(r"^##\s+\[")
DATE_HEADING = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*$")
ANY_H2 = re.compile(r"^##\s")
SUBSECTION_HEADING = re.compile(r"^###\s+([A-Za-z][A-Za-z ]*?)\s*$")

# GitHub rejects a release body above 125,000 characters; stay well under it
# so the truncation trailer always fits.
RELEASE_NOTES_CHAR_LIMIT = 120000

DEFAULT_NEW_CHANGELOG = "# Changelog\n\nAll notable changes to this project are documented in this file.\n"


# ──────────────────────────────────────────────────────────────────
# Fragment discovery and parsing
# ──────────────────────────────────────────────────────────────────


def iter_fragment_paths(fragments_dir: Path) -> list[Path]:
	"""Return fragment files in deterministic (filename sort) order.

	Skips dotfiles, scaffolding (``.gitkeep``, ``README.md``), sub-directories,
	and anything that is not ``*.md`` so a stray note in the directory cannot
	be folded into the changelog by accident.
	"""
	if not fragments_dir.is_dir():
		return []
	found: list[Path] = []
	for entry in fragments_dir.iterdir():
		if not entry.is_file():
			continue
		if entry.name.startswith("."):
			continue
		if entry.name in FRAGMENT_EXCLUDED_NAMES:
			continue
		if entry.suffix.lower() != ".md":
			continue
		found.append(entry)
	return sorted(found, key=lambda path: path.name)


def parse_fragment(path: Path) -> tuple[str, list[str]]:
	"""Return ``(category, body_lines)`` for one fragment file.

	An unrecognised or absent ``<!-- changelog: … -->`` marker resolves to
	DEFAULT_CATEGORY rather than failing — a fragment with a typo'd category
	still ships its entry instead of silently dropping it or breaking a
	release.
	"""
	raw = path.read_text(encoding="utf-8")
	lines = raw.split("\n")
	category = DEFAULT_CATEGORY

	index = 0
	while index < len(lines) and lines[index].strip() == "":
		index += 1
	if index < len(lines):
		marker = CATEGORY_MARKER.match(lines[index].strip())
		if marker:
			category = CATEGORY_BY_LOWER.get(marker.group(1).lower(), DEFAULT_CATEGORY)
			index += 1

	body = lines[index:]
	while body and body[0].strip() == "":
		body.pop(0)
	while body and body[-1].strip() == "":
		body.pop()
	return category, body


# ──────────────────────────────────────────────────────────────────
# Layout detection
# ──────────────────────────────────────────────────────────────────


def detect_layout(text: str) -> str:
	"""Pick the layout from the file's own headings.

	``## [Unreleased]`` or any ``## [version]`` heading means Keep a
	Changelog.  A bare ``## YYYY-MM-DD`` heading means date headings.  An
	empty or heading-less file defaults to date headings, which is the
	layout a consumer repo starting from nothing will grow.
	"""
	for line in text.split("\n"):
		if UNRELEASED_HEADING.match(line):
			return LAYOUT_KEEP_A_CHANGELOG
		if DATE_HEADING.match(line):
			return LAYOUT_DATE_HEADINGS
		if BRACKET_H2.match(line):
			return LAYOUT_KEEP_A_CHANGELOG
	return LAYOUT_DATE_HEADINGS


def _first_h2_index(lines: list[str]) -> int | None:
	for index, line in enumerate(lines):
		if ANY_H2.match(line):
			return index
	return None


def _content_end(lines: list[str], start: int, stop: int) -> int:
	"""Index just past the last non-blank line of ``lines[start:stop]``."""
	end = stop
	while end > start and lines[end - 1].strip() == "":
		end -= 1
	return end


def _category_rank(name: str) -> int:
	try:
		return CATEGORY_ORDER.index(name)
	except ValueError:
		return len(CATEGORY_ORDER)


# ──────────────────────────────────────────────────────────────────
# Insertion planning — every plan entry is a pure line insertion, so an
# assembled CHANGELOG.md can only ever gain lines (never lose or reflow
# them). Plans are applied in descending index order so earlier indices
# stay valid.
# ──────────────────────────────────────────────────────────────────


def _apply_insertions(lines: list[str], insertions: list[tuple[int, list[str]]]) -> list[str]:
	"""Apply pure line insertions, later document positions first.

	Two insertions can share an index — appending to the last ``###``
	subsection of the Unreleased block and creating a new subsection after it
	both target the block's content end. At a shared index the payload applied
	last ends up first, so ties are applied in reverse planning order: the
	caller plans in the order it wants the payloads to appear.
	"""
	result = list(lines)
	ordered = sorted(
		((index, sequence, payload) for sequence, (index, payload) in enumerate(insertions)),
		key=lambda item: (item[0], item[1]),
		reverse=True,
	)
	for index, _sequence, payload in ordered:
		result[index:index] = payload
	return result


def _ensure_unreleased_section(lines: list[str]) -> tuple[list[str], int]:
	"""Return ``(lines, index_of_unreleased_heading)``, creating it if absent."""
	for index, line in enumerate(lines):
		if UNRELEASED_HEADING.match(line):
			return lines, index

	insert_at = _first_h2_index(lines)
	if insert_at is None:
		result = list(lines)
		tail = _content_end(result, 0, len(result))
		payload = ["## [Unreleased]", ""]
		if tail > 0:
			payload = [""] + payload
		result[tail:tail] = payload
		return result, tail + (1 if tail > 0 else 0)

	result = list(lines)
	result[insert_at:insert_at] = ["## [Unreleased]", ""]
	return result, insert_at


def _plan_keep_a_changelog(lines: list[str], grouped: dict[str, list[list[str]]]) -> list[str]:
	lines, unreleased = _ensure_unreleased_section(lines)

	block_end = len(lines)
	for index in range(unreleased + 1, len(lines)):
		if ANY_H2.match(lines[index]):
			block_end = index
			break

	# Existing subsections of the Unreleased block, in file order.
	subsections: list[tuple[str, int, int]] = []
	starts: list[tuple[str, int]] = []
	for index in range(unreleased + 1, block_end):
		match = SUBSECTION_HEADING.match(lines[index])
		if match:
			starts.append((match.group(1).strip(), index))
	for position, (name, start) in enumerate(starts):
		stop = starts[position + 1][1] if position + 1 < len(starts) else block_end
		subsections.append((name, start, stop))

	# First occurrence wins: a hand-maintained Unreleased block can carry the
	# same subsection heading twice, and appending to the first keeps new
	# entries in the canonical group rather than a stray duplicate.
	by_lower: dict[str, tuple[str, int, int]] = {}
	for name, start, stop in subsections:
		by_lower.setdefault(name.lower(), (name, start, stop))

	insertions: list[tuple[int, list[str]]] = []
	for category in CATEGORY_ORDER:
		bodies = grouped.get(category)
		if not bodies:
			continue
		payload_body: list[str] = []
		for position, body in enumerate(bodies):
			if position:
				payload_body.append("")
			payload_body.extend(body)

		existing = by_lower.get(category.lower())
		if existing is not None:
			_, start, stop = existing
			insertions.append((_content_end(lines, start, stop), [""] + payload_body))
			continue

		successor = None
		for name, start, _stop in subsections:
			if _category_rank(name) > _category_rank(category):
				successor = start
				break
		if successor is not None:
			insertions.append((successor, [f"### {category}", ""] + payload_body + [""]))
		else:
			tail = _content_end(lines, unreleased + 1, block_end)
			if tail <= unreleased:
				tail = unreleased + 1
				insertions.append((tail, [f"### {category}", ""] + payload_body + [""]))
			else:
				insertions.append((tail, ["", f"### {category}", ""] + payload_body))

	return _apply_insertions(lines, insertions)


def _plan_date_headings(lines: list[str], bodies: list[list[str]], day: str) -> list[str]:
	payload_body: list[str] = []
	for position, body in enumerate(bodies):
		if position:
			payload_body.append("")
		payload_body.extend(body)

	first_h2 = _first_h2_index(lines)

	if first_h2 is not None:
		match = DATE_HEADING.match(lines[first_h2])
		if match and match.group(1) == day:
			stop = len(lines)
			for index in range(first_h2 + 1, len(lines)):
				if ANY_H2.match(lines[index]):
					stop = index
					break
			return _apply_insertions(
				lines, [(_content_end(lines, first_h2 + 1, stop), [""] + payload_body)]
			)
		return _apply_insertions(
			lines, [(first_h2, [f"## {day}", ""] + payload_body + [""])]
		)

	tail = _content_end(lines, 0, len(lines))
	payload = [f"## {day}", ""] + payload_body
	if tail > 0:
		payload = [""] + payload
	return _apply_insertions(lines, [(tail, payload)])


# ──────────────────────────────────────────────────────────────────
# Subcommand: assemble
# ──────────────────────────────────────────────────────────────────


def assemble(
	repo_root: Path,
	fragments_dir: Path,
	changelog_path: Path,
	day: str,
	dry_run: bool,
) -> dict[str, object]:
	fragment_paths = iter_fragment_paths(fragments_dir)

	if changelog_path.is_file():
		original = changelog_path.read_text(encoding="utf-8")
		created = False
	else:
		original = DEFAULT_NEW_CHANGELOG
		created = True

	layout = detect_layout(original)

	try:
		relative = str(changelog_path.relative_to(repo_root))
	except ValueError:
		relative = str(changelog_path)

	if not fragment_paths:
		# No-op: never rewrite (or create) the file just to prove we ran.
		return {
			"layout": layout,
			"fragments": [],
			"changed": False,
			"created": False,
			"changelog": relative,
			"notes_entries": [],
		}

	parsed = [parse_fragment(path) for path in fragment_paths]
	# Drop fragments whose body is empty — an empty file must not inject a
	# stray blank bullet into a released changelog.
	usable = [
		(path, category, body)
		for path, (category, body) in zip(fragment_paths, parsed)
		if body
	]

	if not usable:
		for path in fragment_paths:
			if not dry_run:
				path.unlink()
		return {
			"layout": layout,
			"fragments": [path.name for path in fragment_paths],
			"changed": False,
			"created": False,
			"changelog": relative,
			"empty_fragments": [path.name for path in fragment_paths],
			"notes_entries": [],
		}

	lines = original.split("\n")

	if layout == LAYOUT_KEEP_A_CHANGELOG:
		grouped: dict[str, list[list[str]]] = {}
		for _path, category, body in usable:
			grouped.setdefault(category, []).append(body)
		updated = _plan_keep_a_changelog(lines, grouped)
	else:
		updated = _plan_date_headings(lines, [body for _p, _c, body in usable], day)

	text = "\n".join(updated)
	if not text.endswith("\n"):
		text += "\n"

	if not dry_run:
		changelog_path.parent.mkdir(parents=True, exist_ok=True)
		changelog_path.write_text(text, encoding="utf-8")
		for path in fragment_paths:
			path.unlink()

	return {
		"layout": layout,
		"fragments": [path.name for path in fragment_paths],
		"changed": text != original or created,
		"created": created,
		"changelog": relative,
		"text": text,
		# Filename order, the same set that was folded above (dry run too).
		"notes_entries": [(category, list(body)) for _path, category, body in usable],
	}


def _render_release_notes(
	layout: str, entries: list[tuple[str, list[str]]]
) -> tuple[str, int]:
	"""Return ``(notes_text, fragments_included)`` for ``--notes-out``.

	Keep a Changelog repos get one ``### <Category>`` block per non-empty
	category in CATEGORY_ORDER (the shape ``_plan_keep_a_changelog`` folds);
	date-heading repos get the bodies as a plain list. Fragments are dropped
	whole once the text would pass RELEASE_NOTES_CHAR_LIMIT, and an ASCII
	trailer names how many were left out. The one exception is a first
	fragment that alone passes the cap: it is cut to the cap, marked
	``...(truncated; see CHANGELOG.md)`` and counted as included.
	"""
	if not entries:
		return "", 0

	if layout == LAYOUT_KEEP_A_CHANGELOG:
		ordered: list[tuple[str, list[str]]] = []
		for category in CATEGORY_ORDER:
			ordered.extend(
				(category, body) for entry_category, body in entries if entry_category == category
			)
	else:
		ordered = [(category, body) for category, body in entries]

	parts: list[str] = []
	length = 0
	included = 0
	current_category: str | None = None
	for category, body in ordered:
		chunk_lines: list[str] = []
		if layout == LAYOUT_KEEP_A_CHANGELOG and category != current_category:
			if parts:
				chunk_lines.append("")
			chunk_lines.extend([f"### {category}", ""])
		elif parts:
			chunk_lines.append("")
		chunk_lines.extend(body)
		chunk = "\n".join(chunk_lines)
		separator = 1 if parts else 0
		if length + separator + len(chunk) > RELEASE_NOTES_CHAR_LIMIT:
			if not parts:
				# One fragment alone passes the cap: publish its head, marked as
				# cut, rather than a trailer-only body (and count it as written).
				head = chunk[:RELEASE_NOTES_CHAR_LIMIT].rstrip()
				parts.append(f"{head}\n\n...(truncated; see CHANGELOG.md)")
				included = 1
			break
		parts.append(chunk)
		length += separator + len(chunk)
		included += 1
		current_category = category

	text = "\n".join(parts)
	omitted = len(ordered) - included
	if omitted:
		trailer = f"...and {omitted} more; see CHANGELOG.md."
		text = f"{text}\n\n{trailer}" if text else trailer
	return text, included


# ──────────────────────────────────────────────────────────────────
# Subcommand: carry (issue #11137)
# ──────────────────────────────────────────────────────────────────


def _block_positions(lines: list[str], needle: list[str], start: int = 0, end: int | None = None) -> list[int]:
	"""Start indices where ``needle`` occurs as contiguous lines in ``lines[start:end]``."""
	stop = len(lines) if end is None else end
	width = len(needle)
	if width == 0:
		return []
	return [
		index
		for index in range(start, stop - width + 1)
		if lines[index : index + width] == needle
	]


def carry_fragment(
	changelog_path: Path, base_fragment: Path, main_fragment: Path
) -> tuple[str | None, str]:
	"""Swap a folded fragment body for a newer version of the same fragment.

	``base_fragment`` is the fragment as it was folded (the merge base);
	``main_fragment`` is the version edited later. Both are parsed with
	``parse_fragment`` so the body matches exactly what ``assemble`` copied.
	Returns ``(new_text, "carried")`` or ``(None, reason)``. Only the body
	lines are replaced where they already are: a changed category marker does
	not move a released entry to another subsection.
	"""
	if changelog_path.is_symlink() or not changelog_path.is_file():
		return None, "changelog_missing"
	_base_category, base_body = parse_fragment(base_fragment)
	_main_category, main_body = parse_fragment(main_fragment)
	if not base_body:
		return None, "base_body_empty"
	if not main_body:
		return None, "main_body_empty"
	text = changelog_path.read_text(encoding="utf-8")
	lines = text.split("\n")
	positions = _block_positions(lines, base_body)
	if not positions:
		return None, "body_not_found"
	if len(positions) > 1:
		return None, "body_ambiguous"
	at = positions[0]
	lines[at : at + len(base_body)] = main_body
	return "\n".join(lines), "carried"


# ──────────────────────────────────────────────────────────────────
# Subcommand: ensure-assets
# ──────────────────────────────────────────────────────────────────


def _render_managed_block() -> list[str]:
	return [MANAGED_BLOCK_BEGIN, *MANAGED_BLOCK_BODY, MANAGED_BLOCK_END]


def ensure_gitattributes(gitattributes_path: Path, dry_run: bool) -> bool:
	"""Add or refresh the managed union block. Returns True when changed.

	Additive by construction: a consumer's own ``.gitattributes`` rules are
	never touched — only the delimited managed block is written.
	"""
	block = _render_managed_block()

	if gitattributes_path.is_file():
		original = gitattributes_path.read_text(encoding="utf-8")
	else:
		original = ""

	lines = original.split("\n") if original else []

	begin_index = None
	end_index = None
	for index, line in enumerate(lines):
		if line.strip() == MANAGED_BLOCK_BEGIN:
			begin_index = index
		elif line.strip() == MANAGED_BLOCK_END and begin_index is not None:
			end_index = index
			break

	if begin_index is not None and end_index is not None:
		if lines[begin_index : end_index + 1] == block:
			return False
		updated = lines[:begin_index] + block + lines[end_index + 1 :]
	else:
		updated = list(lines)
		tail = _content_end(updated, 0, len(updated))
		payload = block if tail == 0 else [""] + block
		updated[tail:tail] = payload

	text = "\n".join(updated)
	if not text.endswith("\n"):
		text += "\n"
	if text == original:
		return False
	if not dry_run:
		gitattributes_path.write_text(text, encoding="utf-8")
	return True


def ensure_assets(repo_root: Path, fragments_dir: Path, dry_run: bool) -> list[str]:
	"""Create changelog.d/.gitkeep and the .gitattributes managed block."""
	changed: list[str] = []

	gitkeep = fragments_dir / GITKEEP_FILENAME
	if not gitkeep.is_file():
		if not dry_run:
			fragments_dir.mkdir(parents=True, exist_ok=True)
			gitkeep.write_text("", encoding="utf-8")
		try:
			changed.append(str(gitkeep.relative_to(repo_root)))
		except ValueError:
			changed.append(str(gitkeep))

	gitattributes = repo_root / GITATTRIBUTES_FILENAME
	if ensure_gitattributes(gitattributes, dry_run):
		changed.append(GITATTRIBUTES_FILENAME)

	return changed


# ──────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────


def write_github_output(pairs: list[tuple[str, str]]) -> None:
	target = os.environ.get("GITHUB_OUTPUT", "")
	if not target:
		return
	try:
		with open(target, "a", encoding="utf-8") as handle:
			for key, value in pairs:
				handle.write(f"{key}={value}\n")
	except OSError as exc:  # pragma: no cover — CI filesystem failure
		print(f"::warning::Could not write GITHUB_OUTPUT: {exc}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument(
		"--repo-root",
		default=".",
		help="Repository root that holds CHANGELOG.md and changelog.d/ (default: cwd).",
	)
	parser.add_argument(
		"--fragments-dir",
		default=None,
		help=f"Fragment directory (default: <repo-root>/{FRAGMENTS_DIRNAME}).",
	)
	parser.add_argument(
		"--changelog",
		default=None,
		help=f"Changelog file (default: <repo-root>/{CHANGELOG_FILENAME}).",
	)
	parser.add_argument(
		"--date",
		default=None,
		help="YYYY-MM-DD heading used in date-heading repos (default: today, UTC).",
	)
	parser.add_argument(
		"--changed-paths-file",
		default=None,
		help="Write one changed repo-relative path per line to this file.",
	)
	parser.add_argument(
		"--notes-out",
		default=None,
		help=(
			"assemble only: write release notes built from the fragments being "
			"folded to this file (written under --dry-run too; empty when no "
			"usable fragment exists)."
		),
	)
	parser.add_argument(
		"--carry-base",
		default=None,
		help="carry only: the fragment as it was folded (merge-base version).",
	)
	parser.add_argument(
		"--carry-main",
		default=None,
		help="carry only: the newer version of the same fragment.",
	)
	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="Report what would change without writing or deleting anything.",
	)
	parser.add_argument(
		"command",
		choices=("assemble", "ensure-assets", "carry"),
		help="assemble: fold fragments into CHANGELOG.md. ensure-assets: create changelog.d/.gitkeep and the .gitattributes managed block. carry: replace a folded fragment body with its newer version.",
	)
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)

	repo_root = Path(args.repo_root).resolve()
	if not repo_root.is_dir():
		print(f"::error::--repo-root '{repo_root}' is not a directory.", file=sys.stderr)
		return 1

	fragments_dir = (
		Path(args.fragments_dir).resolve()
		if args.fragments_dir
		else repo_root / FRAGMENTS_DIRNAME
	)
	changelog_path = (
		Path(args.changelog).resolve() if args.changelog else repo_root / CHANGELOG_FILENAME
	)

	day = args.date or datetime.now(timezone.utc).date().isoformat()
	if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
		print(f"::error::--date '{day}' is not YYYY-MM-DD.", file=sys.stderr)
		return 1

	changed_paths: list[str] = []

	if args.command == "carry":
		if not args.carry_base or not args.carry_main:
			print("::error::carry needs --carry-base and --carry-main.", file=sys.stderr)
			return 1
		# An explicit --changelog was resolved above, which hides a symlink
		# from carry_fragment's guard; refuse it here the same way.
		if args.changelog and Path(args.changelog).is_symlink():
			print("reason=changelog_missing")
			return 2
		try:
			carried_text, reason = carry_fragment(
				changelog_path, Path(args.carry_base), Path(args.carry_main)
			)
			if carried_text is not None and not args.dry_run:
				changelog_path.write_text(carried_text, encoding="utf-8")
		except (OSError, UnicodeDecodeError):
			print("reason=unreadable")
			return 2
		if carried_text is None:
			print(f"reason={reason}")
			return 2
		print("carried")
		return 0

	if args.command == "ensure-assets":
		changed_paths = ensure_assets(repo_root, fragments_dir, args.dry_run)
		print(f"CHANGELOG_ASSETS_V1: changed={len(changed_paths)} dry_run={str(args.dry_run).lower()}")
		for path in changed_paths:
			print(f"CHANGELOG_ASSETS_V1: path={path}")
		write_github_output(
			[
				("changelog_assets_changed", str(len(changed_paths))),
				(
					"changelog_assets_has_changes",
					"true" if changed_paths else "false",
				),
			]
		)
	else:
		try:
			result = assemble(repo_root, fragments_dir, changelog_path, day, args.dry_run)
		except OSError as exc:
			print(f"::error::Changelog assembly failed: {exc}", file=sys.stderr)
			return 1

		fragments = result["fragments"]
		assert isinstance(fragments, list)
		changed = bool(result["changed"])
		notes_suffix = ""
		if args.notes_out:
			notes_entries = result.get("notes_entries") or []
			assert isinstance(notes_entries, list)
			notes_text, notes_count = _render_release_notes(str(result["layout"]), notes_entries)
			try:
				# Always (re)write, even when empty, so a stale file can never be
				# read as this release's notes. A failed write only warns: the
				# fragments are already folded, and a release must never fail
				# because of changelog bookkeeping (the extractor falls back to
				# its placeholder).
				Path(args.notes_out).write_text(
					f"{notes_text}\n" if notes_text else "", encoding="utf-8"
				)
			except OSError as exc:
				print(f"::warning::Could not write --notes-out: {exc}", file=sys.stderr)
				notes_count = 0
			notes_suffix = f" notes_written={notes_count}"
		print(
			"CHANGELOG_ASSEMBLE_V1: "
			f"layout={result['layout']} fragments={len(fragments)} "
			f"changed={str(changed).lower()} dry_run={str(args.dry_run).lower()} "
			f"changelog={result['changelog']}{notes_suffix}"
		)
		for name in fragments:
			print(f"CHANGELOG_ASSEMBLE_V1: fragment={name}")
		if changed:
			changed_paths = [str(result["changelog"]), FRAGMENTS_DIRNAME]
		write_github_output(
			[
				("changelog_assembled", "true" if changed else "false"),
				("changelog_fragment_count", str(len(fragments))),
				("changelog_layout", str(result["layout"])),
			]
		)

	if args.changed_paths_file:
		try:
			Path(args.changed_paths_file).write_text(
				"".join(f"{path}\n" for path in changed_paths), encoding="utf-8"
			)
		except OSError as exc:
			print(f"::error::Could not write --changed-paths-file: {exc}", file=sys.stderr)
			return 1

	return 0


if __name__ == "__main__":
	sys.exit(main())
