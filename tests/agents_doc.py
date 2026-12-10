"""Read agents.md the way the pipeline sees it: with pending agents.d/ fragments folded in.

PRs document new behaviour in ``agents.d/<pr>-<slug>.md`` fragments (CLAUDE.md
§30); ``scripts/assemble_agents.py`` folds them into ``agents.md`` at release
time. A test that asserts something is documented in ``agents.md`` must accept
it while it is still waiting in a fragment, so it reads through ``agents_text``
instead of opening the file directly.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = REPO_ROOT / "scripts" / "assemble_agents.py"
_MODULE_NAME = "assemble_agents_for_tests"
if _MODULE_NAME in sys.modules:
	_assembler = sys.modules[_MODULE_NAME]
else:
	_SPEC = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT)
	_assembler = importlib.util.module_from_spec(_SPEC)
	# dataclasses resolve annotations through sys.modules.
	sys.modules[_MODULE_NAME] = _assembler
	_SPEC.loader.exec_module(_assembler)


def agents_text(repo_root: Path = REPO_ROOT) -> str:
	"""agents.md (or AGENTS.md) with every valid pending fragment folded in."""
	agents_path = _assembler.resolve_agents_path(repo_root)
	text = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
	fragments = _assembler.iter_fragment_paths(repo_root / _assembler.FRAGMENTS_DIRNAME)
	return _assembler.fold(text, fragments)[0]


def agents_section(heading: str, repo_root: Path = REPO_ROOT) -> str:
	"""The ``## <heading>`` section of ``agents_text()``, or "" when there is none.

	The release fold drops a fragment's ``<!-- agents: section="..." -->`` marker
	and appends its text to that section, so a test that checked the marker on
	the fragment checks the text inside the section instead.
	"""
	lines = agents_text(repo_root).splitlines()
	bounds = _assembler._section_bounds(lines, heading)
	return "\n".join(lines[bounds[0]:bounds[1]]) + "\n" if bounds else ""


# Same names as CATEGORY_ORDER in scripts/assemble_changelog.py.
_CHANGELOG_CATEGORIES = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")


def changelog_category(needle: str, repo_root: Path = REPO_ROOT) -> str:
	"""Category of the changelog entry that contains ``needle``, or "" when none does.

	A pending ``changelog.d/`` fragment gives its ``<!-- changelog: <kind> -->``
	marker (``Added`` when it has none); once the release fold has moved it into
	CHANGELOG.md, the ``### `` heading above the entry is the category.
	"""
	for path in sorted((repo_root / "changelog.d").glob("*.md")):
		text = path.read_text(encoding="utf-8")
		if path.name != "README.md" and needle in text:
			marker = re.match(r"<!--\s*changelog:\s*([A-Za-z]+)\s*-->", text)
			return (marker.group(1) if marker else "added").capitalize()
	changelog = repo_root / "CHANGELOG.md"
	heading = ""
	for line in (changelog.read_text(encoding="utf-8") if changelog.exists() else "").splitlines():
		if line.startswith("### "):
			# Only the Keep a Changelog categories count; entry subheadings such
			# as "### For contributors" sit inside a category block.
			if line[4:].strip() in _CHANGELOG_CATEGORIES:
				heading = line[4:].strip()
		elif needle in line:
			return heading
	return ""


def changelog_entry(needle: str, repo_root: Path = REPO_ROOT) -> str:
	"""Text of the changelog entry that contains ``needle``, or "" when none does.

	The pending ``changelog.d/`` fragment's whole text, or, once folded, the
	CHANGELOG.md line that holds the entry.
	"""
	for path in sorted((repo_root / "changelog.d").glob("*.md")):
		text = path.read_text(encoding="utf-8")
		if path.name != "README.md" and needle in text:
			return text
	changelog = repo_root / "CHANGELOG.md"
	for line in (changelog.read_text(encoding="utf-8") if changelog.exists() else "").splitlines():
		if needle in line:
			return line
	return ""


def fragment_or_agents_text(fragment_path: Path, repo_root: Path = REPO_ROOT) -> str:
	"""A pending fragment's text, or the folded agents file once a release fold removed it.

	A release fold deletes ``agents.d/<name>.md`` after writing its blocks into
	``agents.md``, and the forward-merge of ``stable`` brings that deletion to
	``main``. A test that checks a fragment's text reads through this helper so it
	keeps passing on both sides of the fold.
	"""
	if fragment_path.is_file():
		return fragment_path.read_text(encoding="utf-8")
	return agents_text(repo_root)


def documents_section(text: str, heading: str) -> bool:
	"""True when ``text`` targets ``heading`` as a fragment block or holds it as a folded ``##`` heading."""
	return f'<!-- agents: section="{heading}" -->' in text or f"\n## {heading}\n" in text


def changelog_fragment_or_text(fragment_path: Path, repo_root: Path = REPO_ROOT) -> str:
	"""A pending changelog fragment's text, or ``CHANGELOG.md`` once a release fold removed it."""
	if fragment_path.is_file():
		return fragment_path.read_text(encoding="utf-8")
	return (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
