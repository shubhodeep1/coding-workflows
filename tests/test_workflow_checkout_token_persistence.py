#!/usr/bin/env python3
"""Repo-wide guard: GH_PAT support-source checkouts must not persist credentials.

SEC-001 (``analysis/workflow-optimization-2026-12-31.md``, deep audit):
``actions/checkout`` defaults to ``persist-credentials: true``, which writes
the checkout token into ``.codex-workflow-src/.git/config`` as an
``http.extraheader``. When that token is ``GH_PAT``, later agent or
PR-derived steps in the same job can read it from disk. The SEC-001 batches
added ``persist-credentials: false`` to every such checkout; per-workflow
tests only cover single workflows, so this module checks every
``.github/workflows/*.yml`` / ``*.yaml`` file and fails when a GH_PAT
checkout into ``.codex-workflow-src`` (or a ``.codex-workflow-src-*``
snapshot) leaves the token persisted.

Scope (by design): only steps whose ``uses`` starts with ``actions/checkout@``,
whose ``with.path`` is ``.codex-workflow-src`` or starts with
``.codex-workflow-src-`` (for example the ``.codex-workflow-src-main``
snapshots, issue #12743) and whose ``with.token`` contains ``secrets.GH_PAT``.
``with.path`` is compared after normalisation (``./`` prefix, trailing ``/``
and repeated separators removed), so equivalent spellings are selected too.
Checkouts using only ``github.token`` and other paths are not selected.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
SUPPORT_SOURCE_CHECKOUT_PATH = ".codex-workflow-src"
SUPPORT_SOURCE_SNAPSHOT_PREFIX = ".codex-workflow-src-"
# Floor on selected checkouts (51 when issue #12743 widened the selector), so
# a parser or selector regression cannot pass the guard on zero matches.
MIN_EXPECTED_SUPPORT_CHECKOUTS = 40
CHECKOUT_ACTION_PREFIX = "actions/checkout@"
GH_PAT_TOKEN_MARKER = "secrets.GH_PAT"
# Index form `secrets['GH_PAT']`, matched on the lowercased token text.
GH_PAT_TOKEN_INDEX_RE = re.compile(r"secrets\[\s*['\"]gh_pat['\"]\s*\]")

# Explicit exemptions keyed by (repo-relative workflow path, step name), value
# is the reason. Add an entry only for a step that is marked in the workflow
# YAML with a `# persist-credentials kept: <reason>` comment. An entry covers
# every step with that name in that file. Empty: no step keeps the credential.
PERSIST_CREDENTIALS_ALLOWLIST: dict[tuple[str, str], str] = {}


# actions/checkout resolves `path` relative to $GITHUB_WORKSPACE, so `./x`,
# `x/` and `x` all name the same directory. The guard must select every one of
# these forms, or a GH_PAT checkout spelled `./.codex-workflow-src-main` would
# escape it (review finding iss_31d77b6efda7e6a1, PR #12745).
def _is_support_source_path(value: Any) -> bool:
	if not isinstance(value, str):
		return False
	stripped = value.strip()
	if not stripped:
		return False
	normalized = posixpath.normpath(stripped)
	return (
		normalized == SUPPORT_SOURCE_CHECKOUT_PATH
		or normalized.startswith(SUPPORT_SOURCE_SNAPSHOT_PREFIX)
	)


def _workflow_files() -> list[Path]:
	return sorted([*WORKFLOWS_DIR.glob("*.yml"), *WORKFLOWS_DIR.glob("*.yaml")])


def _gh_pat_support_checkouts() -> list[tuple[str, str, str, dict[str, Any]]]:
	"""Return (workflow path, job id, step name, with mapping) for each match."""
	matches: list[tuple[str, str, str, dict[str, Any]]] = []
	for path in _workflow_files():
		document = yaml.safe_load(path.read_text(encoding="utf-8"))
		if not isinstance(document, dict):
			continue
		jobs = document.get("jobs")
		if not isinstance(jobs, dict):
			continue
		relative = path.relative_to(REPO_ROOT).as_posix()
		for job_id, job in jobs.items():
			if not isinstance(job, dict):
				continue
			steps = job.get("steps")
			if not isinstance(steps, list):
				continue
			for index, step in enumerate(steps):
				if not isinstance(step, dict):
					continue
				if not str(step.get("uses", "")).startswith(CHECKOUT_ACTION_PREFIX):
					continue
				with_block = step.get("with")
				if not isinstance(with_block, dict):
					continue
				if not _is_support_source_path(with_block.get("path")):
					continue
				# GitHub resolves secret names case-insensitively, so
				# `secrets.gh_pat` must be selected too.
				token_text = str(with_block.get("token", "")).lower()
				if (
					GH_PAT_TOKEN_MARKER.lower() not in token_text
					and not GH_PAT_TOKEN_INDEX_RE.search(token_text)
				):
					continue
				step_name = step.get("name")
				if not isinstance(step_name, str) or not step_name:
					step_name = f"<unnamed step #{index}>"
				matches.append((relative, str(job_id), step_name, with_block))
	return matches


def _persist_credentials_disabled(value: Any) -> bool:
	# Fail closed: an unset key means actions/checkout persists the token.
	return value is False or value == "false"


def test_is_support_source_path_normalizes_equivalent_forms() -> None:
	selected_forms = [
		".codex-workflow-src",
		"./.codex-workflow-src",
		".codex-workflow-src/",
		"./.codex-workflow-src-main",
		"././.codex-workflow-src-main/",
		".//.codex-workflow-src-main",
	]
	for form in selected_forms:
		assert _is_support_source_path(form), (
			f"{form!r} names the support-source checkout directory and must be selected"
		)
	rejected_forms: list[Any] = [
		None,
		123,
		"",
		".",
		"./",
		".codex-workflow-srcX",
		"other/.codex-workflow-src",
		".codex-workflow-src/sub",
	]
	for form in rejected_forms:
		assert not _is_support_source_path(form), (
			f"{form!r} is not a support-source checkout path and must not be selected"
		)


def test_selector_finds_gh_pat_support_checkouts() -> None:
	assert _workflow_files(), f"No workflow files found under {WORKFLOWS_DIR}"
	matches = _gh_pat_support_checkouts()
	assert matches, (
		"Selector found no GH_PAT checkouts into "
		f"{SUPPORT_SOURCE_CHECKOUT_PATH!r}[-*]; a parser or selector regression "
		"would turn the persist-credentials guard into a no-op."
	)
	assert len(matches) >= MIN_EXPECTED_SUPPORT_CHECKOUTS, (
		f"Selector found only {len(matches)} GH_PAT support-source checkout(s); "
		f"expected at least {MIN_EXPECTED_SUPPORT_CHECKOUTS}. A parser or "
		"selector regression may be hiding checkouts from the guard."
	)


def test_gh_pat_support_checkouts_disable_persisted_credentials() -> None:
	offenders = []
	for relative, job_id, step_name, with_block in _gh_pat_support_checkouts():
		if (relative, step_name) in PERSIST_CREDENTIALS_ALLOWLIST:
			continue
		value = with_block.get("persist-credentials", "<unset>")
		if _persist_credentials_disabled(value):
			continue
		offenders.append(
			f'{relative} job={job_id} step="{step_name}" persist-credentials={value!r}'
		)
	assert not offenders, (
		"GH_PAT checkout(s) into "
		f"{SUPPORT_SOURCE_CHECKOUT_PATH}[-*] persist the token in .git/config "
		"(SEC-001):\n  "
		+ "\n  ".join(offenders)
		+ "\nAdd `persist-credentials: false` to each step's `with:` block, or, "
		"if the credential must stay, mark the step with "
		"`# persist-credentials kept: <reason>` and add an entry to "
		"PERSIST_CREDENTIALS_ALLOWLIST."
	)


def test_allowlist_entries_are_live_and_justified() -> None:
	selected = {
		(relative, step_name)
		for relative, _job_id, step_name, _with in _gh_pat_support_checkouts()
	}
	problems = []
	for key, reason in PERSIST_CREDENTIALS_ALLOWLIST.items():
		if key not in selected:
			problems.append(f"{key!r}: matches no selected GH_PAT support checkout")
		if not isinstance(reason, str) or not reason.strip():
			problems.append(f"{key!r}: reason must be a non-empty string")
	assert not problems, "Stale or unjustified allowlist entries:\n  " + "\n  ".join(problems)
