#!/usr/bin/env python3
"""Fail on a workflow file that has a key twice in one mapping or is not YAML.

Issue #12392. Git merges two additions to the same block without a conflict
when they sit on different lines. On 2026-12-28 the merge of PR #12374 with
`main` (which had gained PR #12312) gave the checkout step of
`tests-main-delta` in `.github/workflows/ci.yml` the key `timeout-minutes`
twice. Each side was valid on its own. GitHub created zero-job `failure`
runs ("This run likely failed because of a workflow file issue") and no
check, so nothing on the pull request reported it.

The `pr-body-lint` job of `.github/workflows/pr-checks.yml` runs this script
on the workflow files that differ between the PR merge commit and either of
its parents. Usage:

	check_workflow_yaml_keys.py [--] PATH...

One line per file on stdout:

	WORKFLOW_YAML_KEYS file=<path> outcome=<ok|duplicate_key|parse_error> key=<key|-> line=<n|0>

plus one `::error` workflow command per finding. Exit 0 when every file is
`ok`, 1 when any file is not (every file is still checked), 2 on a usage
error.

The loader is a SafeLoader subclass: only the safe constructors run. The
duplicate check walks the composed node graph once before construction
(each node once, by `id()`, with an explicit stack), so aliases cannot make
it expand exponentially and deep nesting cannot hit the recursion limit.
Merge keys (`<<`) are not compared with the explicit keys of their mapping
and resolve normally during construction: an explicit key overriding a
merged one is not a duplicate. A second `<<` in one mapping is a duplicate
(key `<<`). Keys are compared by their raw scalar text,
the way GitHub reads them, so `on:` and `"on":` in one mapping are the same
key.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import stat
import sys

try:
	import yaml
	from yaml.nodes import MappingNode, SequenceNode
except ImportError:  # pragma: no cover - exercised only without PyYAML
	yaml = None

LOG_PREFIX = "WORKFLOW_YAML_KEYS"
ANNOTATION_TITLE = "Workflow YAML check (not the PR-body lint)"
KEY_MAX_CHARS = 80
PROBLEM_MAX_CHARS = 200
MERGE_TAG = "tag:yaml.org,2002:merge"

OUTCOME_OK = "ok"
OUTCOME_DUPLICATE_KEY = "duplicate_key"
OUTCOME_PARSE_ERROR = "parse_error"


@dataclasses.dataclass
class Finding:
	path: str
	outcome: str
	key: str = ""
	line: int = 0
	first_line: int = 0
	problem: str = ""


class _DuplicateKeyError(Exception):
	def __init__(self, key: str, line: int, first_line: int):
		super().__init__(key)
		self.key = key
		self.line = line
		self.first_line = first_line


def _mark_line(mark) -> int:
	if mark is None:
		return 0
	return int(getattr(mark, "line", -1)) + 1


def _find_duplicate_key(root) -> None:
	"""Raise _DuplicateKeyError for the first mapping that repeats a key."""
	seen_nodes: set[int] = set()
	stack = [root]
	while stack:
		node = stack.pop()
		if node is None or id(node) in seen_nodes:
			continue
		seen_nodes.add(id(node))
		if isinstance(node, MappingNode):
			first_lines: dict[str, int] = {}
			merge_first_line = 0
			for key_node, value_node in node.value:
				stack.append(value_node)
				if key_node.tag == MERGE_TAG:
					# Counted on their own: never compared with explicit keys.
					merge_line = _mark_line(key_node.start_mark)
					if merge_first_line:
						raise _DuplicateKeyError("<<", merge_line, merge_first_line)
					merge_first_line = merge_line
					continue
				stack.append(key_node)
				if isinstance(key_node.value, str):
					key_text = key_node.value
					key_line = _mark_line(key_node.start_mark)
					if key_text in first_lines:
						raise _DuplicateKeyError(key_text, key_line, first_lines[key_text])
					first_lines[key_text] = key_line
		elif isinstance(node, SequenceNode):
			stack.extend(node.value)


if yaml is not None:
	_BASE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

	class _WorkflowKeysLoader(_BASE_LOADER):  # type: ignore[misc, valid-type]
		"""SafeLoader that rejects a key repeated in one mapping."""

		def construct_document(self, node):
			_find_duplicate_key(node)
			return super().construct_document(node)


def _clean(value: str, limit: int | None = None) -> str:
	"""A log value: no whitespace or control character, bounded length."""
	cleaned = "".join("_" if (ch.isspace() or not ch.isprintable()) else ch for ch in value)
	if limit is not None and len(cleaned) > limit:
		cleaned = cleaned[:limit] + "..."
	return cleaned or "-"


def _escape_data(value: str) -> str:
	return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(value: str) -> str:
	return _escape_data(value).replace(":", "%3A").replace(",", "%2C")


def _yaml_problem(exc: Exception) -> str:
	# Only the parser's problem/context text, never str(exc), which quotes
	# a snippet of the file.
	parts = [part for part in (getattr(exc, "context", None), getattr(exc, "problem", None)) if part]
	text = "; ".join(str(part) for part in parts) or type(exc).__name__
	return text[:PROBLEM_MAX_CHARS]


def check_file(path: str) -> Finding:
	try:
		file_stat = os.lstat(path)
	except OSError:
		return Finding(path, OUTCOME_PARSE_ERROR, problem="unreadable")
	if not stat.S_ISREG(file_stat.st_mode):
		# Never follow a symlink: the PR controls it and could point it at
		# a runner file whose content would end up in the log.
		return Finding(path, OUTCOME_PARSE_ERROR, problem="not a regular file")
	try:
		with open(path, "r", encoding="utf-8") as handle:
			text = handle.read()
	except UnicodeDecodeError:
		return Finding(path, OUTCOME_PARSE_ERROR, problem="not valid UTF-8")
	except OSError:
		return Finding(path, OUTCOME_PARSE_ERROR, problem="unreadable")
	loader = _WorkflowKeysLoader(text)
	try:
		node = loader.get_single_node()
		if node is None:
			return Finding(path, OUTCOME_PARSE_ERROR, problem="empty document")
		loader.construct_document(node)
	except _DuplicateKeyError as exc:
		return Finding(path, OUTCOME_DUPLICATE_KEY, key=exc.key, line=exc.line, first_line=exc.first_line)
	except yaml.YAMLError as exc:
		mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
		return Finding(path, OUTCOME_PARSE_ERROR, line=_mark_line(mark), problem=_yaml_problem(exc))
	except (ValueError, TypeError, RecursionError) as exc:
		# A safe constructor that rejects a value (e.g. an unhashable key).
		return Finding(path, OUTCOME_PARSE_ERROR, problem=type(exc).__name__)
	finally:
		loader.dispose()
	return Finding(path, OUTCOME_OK)


def format_log_line(finding: Finding) -> str:
	key = _clean(finding.key, KEY_MAX_CHARS) if finding.key else "-"
	return (
		f"{LOG_PREFIX} file={_clean(finding.path)} outcome={finding.outcome} "
		f"key={key} line={finding.line}"
	)


def format_annotation(finding: Finding) -> str:
	if finding.outcome == OUTCOME_DUPLICATE_KEY:
		key = _clean(finding.key, KEY_MAX_CHARS)
		message = (
			f"The merge of this pull request with its base has key '{key}' twice in one mapping "
			f"(line {finding.first_line} and line {finding.line}). Each side can be valid on its own: "
			"git merges two additions to the same block without a conflict. GitHub does not start any "
			"run for this workflow file. Merge the base branch into this branch and keep one of the two "
			"keys. This is not a CLAUDE.md §19 auto-close keyword violation."
		)
	else:
		message = (
			f"{finding.path} in the merge of this pull request with its base is not valid YAML "
			f"({finding.problem}). Each side can be valid on its own: git merges two changes to "
			"the same block without a conflict. GitHub does not start any run for this workflow file. "
			"Merge the base branch into this branch and fix the file. This is not a CLAUDE.md §19 "
			"auto-close keyword violation."
		)
	properties = f"file={_escape_property(finding.path)},line={finding.line},title={_escape_property(ANNOTATION_TITLE)}"
	return f"::error {properties}::{_escape_data(message)}"


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("paths", nargs="+", help="workflow files to check")
	args = parser.parse_args(argv)
	if yaml is None:
		print(f"{LOG_PREFIX} outcome=error reason=pyyaml_missing", flush=True)
		return 1
	failed = 0
	for path in args.paths:
		finding = check_file(path)
		print(format_log_line(finding), flush=True)
		if finding.outcome != OUTCOME_OK:
			failed += 1
			print(format_annotation(finding), flush=True)
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
