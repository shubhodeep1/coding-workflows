#!/usr/bin/env python3
"""Host-side keyed JSON union of `.github/ai/consumer_activation_gates.json` (#12579).

Background
==========

Integration-sync PR #12423 (orchestrator/project-12405, run 52679864017)
failed closed with ``sandbox_path_host_only``: its merge with ``main``
conflicted on `.github/ai/consumer_activation_gates.json` because each side
added a different default-off variable next to the other in the sorted
``not_consumer_opt_in`` list. The resolver sandbox refuses every
`.github/ai/` path, and the host-only take-base is off on
``orchestrator/project-*`` heads.

``scripts/review_conflict_prepare.sh`` now resolves that path on the trusted
runner as a keyed union by ``variable``: the base side's entries are kept as
they are, and each entry only HEAD has is added. Every unsafe shape (an entry
edited or deleted, a variable moved between lists, malformed JSON, an off
switch, an untrusted validator) leaves the path unmerged. These tests run the
live shell regions of the prepare script against real conflicted
``git merge --no-commit`` scratch repositories built from their own fixtures.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PREPARE = REPO_ROOT / "scripts" / "review_conflict_prepare.sh"
SCRIPTS_DIR = REPO_ROOT / "scripts"
SHIPPED_GATES = REPO_ROOT / ".github" / "ai" / "consumer_activation_gates.json"

sys.path.insert(0, str(SCRIPTS_DIR))
from consumer_activation_gates import validate_gate_list  # noqa: E402

GATES = ".github/ai/consumer_activation_gates.json"
SCHEMA = "consumer_activation_gates.v1"
PROJECT_BRANCH = "orchestrator/project-12405"
PR_BRANCH = "ai/issue-12579"
GATE = {
	"variable": "PLAN_AUTOPILOT_ENABLED",
	"introduced_in": 10133,
	"introduced_sha": None,
	"title": "Decide on plan autopilot (PLAN_AUTOPILOT_ENABLED)",
	"instructions": "Set PLAN_AUTOPILOT_ENABLED to true or false.",
}
NEW_GATE = {
	"variable": "NEW_GATE_ENABLED",
	"introduced_in": 12000,
	"introduced_sha": None,
	"title": "Decide on the new gate (NEW_GATE_ENABLED)",
	"instructions": "Set NEW_GATE_ENABLED to true or false.",
}


def _exempt(variable: str, reason: str | None = None) -> dict:
	return {"variable": variable, "reason": reason or f"{variable} is a default-off rollout flag."}


BASE_EXEMPT = [_exempt("AAA_ENABLED"), _exempt("ZZZ_ENABLED")]
# The PR #12423 shape: HEAD adds two flags, main adds one, all in the same slot.
OURS_ADDED = [_exempt("GH_APP_READ_ENABLED"), _exempt("GH_RETRY_READ_ROUTING_ENABLED")]
THEIRS_ADDED = [_exempt("INTEGRATION_JUDGE_SUPERSEDE_ENABLED")]


def _doc(exempt: list[dict], gates: list[dict] | None = None) -> dict:
	return {"schema": SCHEMA, "gates": list(gates if gates is not None else [GATE]), "not_consumer_opt_in": list(exempt)}


def _dump(doc: dict, indent: int = 2) -> str:
	return json.dumps(doc, indent=indent, ensure_ascii=False) + "\n"


BASE_TEXT = _dump(_doc(BASE_EXEMPT))
OURS_TEXT = _dump(_doc([BASE_EXEMPT[0], *OURS_ADDED, BASE_EXEMPT[1]]))
THEIRS_TEXT = _dump(_doc([BASE_EXEMPT[0], *THEIRS_ADDED, BASE_EXEMPT[1]]))
UNION_TEXT = _dump(_doc([BASE_EXEMPT[0], *OURS_ADDED, *THEIRS_ADDED, BASE_EXEMPT[1]]))


def _prepare_text() -> str:
	return PREPARE.read_text(encoding="utf-8")


def _union_region(text: str) -> str:
	start = text.index('MANIFEST_UNION_PATH=".ai/.workspace_source_manifest.txt"')
	end = text.index("# When the allowlist is empty there is nothing for Codex to", start)
	region = text[start:end]
	assert "# >>> consumer activation gate list union" in region and "# <<< consumer activation gate list union" in region
	return region


def _fallthrough_region(text: str) -> str:
	start = text.index('_det_commit_label="${_det_commit_label:-Manifest union-merge}"\n')
	end = text.index("# The stderr file is no longer needed past this point", start)
	return text[start:end]


def _fingerprint_and_deferred_block(text: str) -> str:
	start = text.index("# Fingerprint-violation expansion of the resolver working set.")
	end = text.index('CONFLICT_RESOLVER_SEMBLE_QUERY_FILE="${CONFLICT_RESOLVER_SEMBLE_QUERY_FILE:-', start)
	return text[start:end]


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"}
	for name in (
		"CONFLICT_ACTIVATION_GATES_UNION_ENABLED",
		"CONFLICT_GITLEAKSIGNORE_UNION_ENABLED",
		"CONFLICT_MANIFEST_UNION_ENABLED",
		"SUPPORT_SCRIPTS_DIR",
		"TARGET_BRANCH",
		"HEAD_REF",
		"PR_NUMBER",
	):
		env.pop(name, None)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=check, text=True, capture_output=True)


def _write(repo: Path, rel: str, text: str) -> None:
	path = repo / rel
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _make_conflict(
	repo: Path,
	*,
	ours: str = OURS_TEXT,
	theirs: str = THEIRS_TEXT,
	head: str = PR_BRANCH,
	base: str | None = BASE_TEXT,
	other_conflict: bool = False,
) -> None:
	"""Leave ``repo`` on ``head`` mid-merge of ``main`` with the gate list conflicted."""
	_git(repo, "init", "-q", "-b", "main")
	_git(repo, "config", "user.name", "t")
	_git(repo, "config", "user.email", "t@t")
	if base is not None:
		_write(repo, GATES, base)
	_write(repo, "other.txt", "base\n")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "base")

	_git(repo, "checkout", "-q", "-b", head)
	_write(repo, GATES, ours)
	if other_conflict:
		_write(repo, "other.txt", "ours\n")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "ours")

	_git(repo, "checkout", "-q", "main")
	_write(repo, GATES, theirs)
	if other_conflict:
		_write(repo, "other.txt", "theirs\n")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "theirs")

	_git(repo, "checkout", "-q", head)
	merge = _git(repo, "merge", "--no-commit", "--no-ff", "main", check=False)
	assert merge.returncode != 0, "fixture must produce a conflicted merge"
	assert _git(repo, "ls-files", "-u", "--", GATES).stdout.strip(), "the gate list must be unmerged"


_UNSET = object()


def _run(
	repo: Path,
	tmp: Path,
	*,
	head: str = PR_BRANCH,
	switch: str | None = None,
	fingerprints: dict | None = None,
	support: object = _UNSET,
) -> tuple[subprocess.CompletedProcess[str], Path]:
	runtime_dir = tmp / "runtime"
	runtime_dir.mkdir()
	github_env = tmp / "github.env"
	stash = tmp / "stash"
	stash.mkdir()
	allowlist = runtime_dir / "resolver_unmerged_allowlist.txt"
	fp_file = runtime_dir / "integration_fingerprints.json"
	fp_file.write_text(json.dumps(fingerprints or {
		"1500": {"issue": 1500, "pr": 1501, "must_contain": [{"file": "other.txt", "regex": "^base$"}], "must_not_contain": []},
	}), encoding="utf-8")
	support_line = ""
	if support is _UNSET:
		support_line = f"SUPPORT_SCRIPTS_DIR={SCRIPTS_DIR!s}"
	elif support is not None:
		support_line = f"SUPPORT_SCRIPTS_DIR={support!s}"
	text = _prepare_text()
	integration = head.startswith("orchestrator/project-")
	script = f"""set -euo pipefail
RUNTIME_DIR={runtime_dir!s}
GITHUB_ENV={github_env!s}
RESOLVE_STASH={stash!s}
_merge_stderr_file="$(mktemp)"
_merge_exit=1
IS_WORKFLOW_SOURCE_REPO=true
HEAD_REF={head}
TARGET_BRANCH={head}
BASE_BRANCH=main
PR_NUMBER=12423
{support_line}
RESOLVER_ALLOWLIST_FILE={allowlist!s}
RESOLVER_FINGERPRINT_ONLY_PATHS_FILE={runtime_dir / "resolver_fingerprint_only_paths.txt"!s}
git diff --name-only --diff-filter=U | sort -u > "${{RESOLVER_ALLOWLIST_FILE}}"
_resolver_allowlist_count="$(wc -l < "${{RESOLVER_ALLOWLIST_FILE}}" | tr -d '[:space:]')"
_ff_defer_commit=false
_ghm_resolved=false
_ghm_resolved_paths=""
_ghm_defer_commit=false
GUARD_HOOK_LIVE_PATH=.claude/hooks/session-start.sh
_ai_resolved=false
_ai_defer_commit=false
{_union_region(text)}
{_fallthrough_region(text)}
CONFLICTED_FILES_RAW="$(git diff --name-only --diff-filter=U 2>/dev/null || true)"
IS_INTEGRATION_SYNC={"true" if integration else "false"}
INTEGRATION_FINGERPRINTS_FILE={fp_file!s}
SUPPORT_SCRIPTS_DIR={SCRIPTS_DIR!s}
{_fingerprint_and_deferred_block(text)}
echo "CAG_RESOLVED=${{_cag_resolved}}"
echo "REGION_FELL_THROUGH"
"""
	env = _env()
	if switch is not None:
		env["CONFLICT_ACTIVATION_GATES_UNION_ENABLED"] = switch
	result = subprocess.run(["bash", "-c", script], cwd=repo, env=env, text=True, capture_output=True)
	return result, runtime_dir


def _union_lines(out: str) -> list[str]:
	return [line for line in out.splitlines() if line.startswith("CONFLICT_RESOLVER_ACTIVATION_GATES_UNION ")]


def _variables(doc: dict) -> list[str]:
	return [e["variable"] for e in doc["gates"]] + [e["variable"] for e in doc["not_consumer_opt_in"]]


def _assert_unmerged_skip(repo: Path, out: str, reason: str, stages: str = "1 2 3") -> None:
	assert _union_lines(out) == [f"CONFLICT_RESOLVER_ACTIVATION_GATES_UNION pr=12423 outcome=skip reason={reason} stages={stages} added=0"], out
	assert _git(repo, "ls-files", "-u", "--", GATES).stdout.strip(), "the path stays unmerged (fail closed)"
	assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "ours", "no commit on a skip"
	assert "REGION_FELL_THROUGH" in out


def _scratch(tmp_name: str) -> tuple[Path, Path]:
	tmp = Path(tmp_name)
	repo = tmp / "repo"
	repo.mkdir()
	return tmp, repo


def test_disjoint_adjacent_exempt_additions_are_unioned_and_committed() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert _union_lines(out) == ["CONFLICT_RESOLVER_ACTIVATION_GATES_UNION pr=12423 outcome=merged reason=union stages=1 2 3 added=2"]
		assert "Consumer activation gate list union: no other unmerged paths" in out
		assert "REGION_FELL_THROUGH" not in out
		assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "[ai-merge-resolve] resolve merge conflicts"
		assert len(_git(repo, "log", "-1", "--format=%P").stdout.split()) == 2, "must be a two-parent merge commit"
		committed = _git(repo, "show", f"HEAD:{GATES}").stdout
		assert committed == UNION_TEXT
		doc = validate_gate_list(json.loads(committed))
		expected = {"PLAN_AUTOPILOT_ENABLED", "AAA_ENABLED", "ZZZ_ENABLED", "GH_APP_READ_ENABLED",
			"GH_RETRY_READ_ROUTING_ENABLED", "INTEGRATION_JUDGE_SUPERSEDE_ENABLED"}
		assert set(_variables(doc)) == expected
		# Dropping HEAD's additions gives main's file back byte for byte.
		ours_only = {e["variable"] for e in OURS_ADDED}
		doc["not_consumer_opt_in"] = [e for e in doc["not_consumer_opt_in"] if e["variable"] not in ours_only]
		assert _dump(doc) == THEIRS_TEXT
		assert (repo / GATES).read_text(encoding="utf-8") == UNION_TEXT
		assert "CONFLICT_RESOLVED=true" in (tmp / "github.env").read_text(encoding="utf-8")


def test_integration_branch_defers_commit_until_fingerprint_check() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, head=PROJECT_BRANCH)
		result, _runtime_dir = _run(repo, tmp, head=PROJECT_BRANCH)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "consumer activation gate list union: integration-sync branch; deferring the merge commit" in out
		assert "consumer activation gate list union: deferring the merge commit until the integration fingerprint check" in out
		assert out.index("deferring the merge commit") < out.index("integration fingerprints verified on the merged tree")
		assert "Consumer activation gate list union: integration fingerprints verified on the merged tree" in out
		assert "REGION_FELL_THROUGH" not in out
		assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "[ai-merge-resolve] resolve merge conflicts"
		assert len(_git(repo, "log", "-1", "--format=%P").stdout.split()) == 2
		assert _git(repo, "show", f"HEAD:{GATES}").stdout == UNION_TEXT


def test_head_only_gate_entry_is_appended_to_gates() -> None:
	ours = _dump(_doc([BASE_EXEMPT[0], *OURS_ADDED, BASE_EXEMPT[1]], gates=[GATE, NEW_GATE]))
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=ours)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "outcome=merged reason=union stages=1 2 3 added=3" in out
		doc = json.loads(_git(repo, "show", f"HEAD:{GATES}").stdout)
		assert doc["gates"] == [GATE, NEW_GATE]
		assert doc == json.loads(UNION_TEXT) | {"gates": [GATE, NEW_GATE]}


def test_add_add_without_base_is_unioned() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, base=None)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "outcome=merged reason=union stages=2 3 added=2" in out
		assert _git(repo, "show", f"HEAD:{GATES}").stdout == UNION_TEXT


def test_same_variable_with_different_reason_fails_closed() -> None:
	ours = _dump(_doc([BASE_EXEMPT[0], _exempt("MID_ENABLED", "ours"), BASE_EXEMPT[1]]))
	theirs = _dump(_doc([BASE_EXEMPT[0], _exempt("MID_ENABLED", "theirs"), BASE_EXEMPT[1]]))
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=ours, theirs=theirs)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "same_key_edit")


@pytest.mark.parametrize("side", ["ours", "theirs"])
def test_deletion_on_either_side_fails_closed(side: str) -> None:
	# The deleted ZZZ_ENABLED entry sits next to the other side's insertion,
	# so git reports a text conflict.
	deleted_ours = _dump(_doc([BASE_EXEMPT[0], *OURS_ADDED]))
	deleted_theirs = _dump(_doc([BASE_EXEMPT[0], *THEIRS_ADDED]))
	ours, theirs = (deleted_ours, THEIRS_TEXT) if side == "ours" else (OURS_TEXT, deleted_theirs)
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=ours, theirs=theirs)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "deletion")


def test_variable_in_different_lists_fails_closed() -> None:
	moved = dict(NEW_GATE)
	ours = _dump(_doc([BASE_EXEMPT[0], *OURS_ADDED, BASE_EXEMPT[1]], gates=[GATE, moved]))
	theirs = _dump(_doc([BASE_EXEMPT[0], *THEIRS_ADDED, _exempt("NEW_GATE_ENABLED"), BASE_EXEMPT[1]]))
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=ours, theirs=theirs)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "cross_list")


@pytest.mark.parametrize("switch, reason, warns", [("false", "disabled", False), ("FALSE", "disabled", False), ("bogus", "switch_invalid", True)])
def test_kill_switch_false_and_unrecognised_value_skip(switch: str, reason: str, warns: bool) -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo)
		result, _runtime_dir = _run(repo, tmp, switch=switch)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, reason)
		assert ("::warning::consumer activation gate list union: CONFLICT_ACTIVATION_GATES_UNION_ENABLED has an unrecognised value" in out) is warns


def test_switch_true_in_any_case_is_on() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo)
		result, _runtime_dir = _run(repo, tmp, switch="TRUE")
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "outcome=merged reason=union" in out


def test_noncanonical_base_side_fails_closed() -> None:
	theirs = _dump(_doc([BASE_EXEMPT[0], *THEIRS_ADDED, BASE_EXEMPT[1]]), indent=4)
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, theirs=theirs)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "noncanonical")


def test_top_level_edit_fails_closed() -> None:
	ours_doc = _doc([BASE_EXEMPT[0], *OURS_ADDED, BASE_EXEMPT[1]])
	ours_doc["note"] = "extra"
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=_dump(ours_doc))
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		# validate_gate_list ignores unknown top-level keys, so the
		# top-level comparison is what refuses this shape.
		_assert_unmerged_skip(repo, out, "top_level_edit")


def test_validator_unavailable_when_support_dir_unset() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo)
		result, _runtime_dir = _run(repo, tmp, support=None)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "validator_unavailable")


def test_validator_unavailable_when_module_is_a_symlink() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		support = tmp / "support"
		support.mkdir()
		for name in ("consumer_activation_gates.py", "operator_step_issue.py"):
			os.symlink(SCRIPTS_DIR / name, support / name)
		_make_conflict(repo)
		result, _runtime_dir = _run(repo, tmp, support=support)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, "validator_unavailable")


@pytest.mark.parametrize(
	"ours, reason",
	[
		(OURS_TEXT.replace(f'"schema": "{SCHEMA}",', f'"schema": "{SCHEMA}",\n  "schema": "{SCHEMA}",', 1), "malformed"),
		("{not json\n" + OURS_TEXT, "malformed"),
		(OURS_TEXT.replace('"variable": "GH_APP_READ_ENABLED"', '"variable": "gh_app_read_enabled"'), "invalid"),
	],
)
def test_malformed_or_invalid_head_fails_closed(ours: str, reason: str) -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, ours=ours)
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		_assert_unmerged_skip(repo, out, reason)


def test_symlink_stage_fails_closed() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_git(repo, "init", "-q", "-b", "main")
		_git(repo, "config", "user.name", "t")
		_git(repo, "config", "user.email", "t@t")
		_write(repo, GATES, BASE_TEXT)
		_git(repo, "add", "-A")
		_git(repo, "commit", "-qm", "base")
		_git(repo, "checkout", "-q", "-b", PR_BRANCH)
		(repo / GATES).unlink()
		os.symlink("/etc/passwd", repo / GATES)
		_git(repo, "add", "-A")
		_git(repo, "commit", "-qm", "ours")
		_git(repo, "checkout", "-q", "main")
		_write(repo, GATES, THEIRS_TEXT)
		_git(repo, "commit", "-qam", "theirs")
		_git(repo, "checkout", "-q", PR_BRANCH)
		_git(repo, "merge", "--no-commit", "--no-ff", "main", check=False)
		assert _git(repo, "ls-files", "-u", "--", GATES).stdout.strip()
		result, _runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		lines = _union_lines(out)
		assert len(lines) == 1 and "outcome=skip" in lines[0], out
		assert "reason=not_regular" in lines[0] or "reason=stage_shape" in lines[0], out
		assert _git(repo, "ls-files", "-u", "--", GATES).stdout.strip()


def test_integration_fingerprint_flag_on_gate_list_is_waived_after_union() -> None:
	fingerprints = {"615": {"issue": 615, "pr": 621, "must_contain": [{"file": GATES, "regex": "NEVER_PRESENT_TOKEN"}], "must_not_contain": []}}
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, head=PROJECT_BRANCH)
		result, runtime_dir = _run(repo, tmp, head=PROJECT_BRANCH, fingerprints=fingerprints)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "::warning::consumer activation gate list union: waived a merged sub-issue fingerprint violation on .github/ai/consumer_activation_gates.json" in out
		assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "[ai-merge-resolve] resolve merge conflicts"
		assert not (runtime_dir / "resolver_fingerprint_only_paths.txt").exists()


def test_integration_violation_on_other_file_hands_off_to_resolver_without_committing() -> None:
	fingerprints = {"1500": {"issue": 1500, "pr": 1501, "must_contain": [{"file": "other.txt", "regex": "^never$"}], "must_not_contain": []}}
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, head=PROJECT_BRANCH)
		result, runtime_dir = _run(repo, tmp, head=PROJECT_BRANCH, fingerprints=fingerprints)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "unhandled reason=integration_sync detail=fingerprint_violations" not in out
		assert "consumer activation gate list union: the merged tree fails merged sub-issue fingerprints; handing the violating path(s) to the resolver" in out
		assert "REGION_FELL_THROUGH" in out
		assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "ours"
		assert _git(repo, "ls-files", "-u", "--", GATES).stdout == ""
		allowlist = (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").split()
		assert "other.txt" in allowlist and GATES not in allowlist


def test_mixed_conflict_stages_gate_list_and_leaves_others_for_resolver() -> None:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp, repo = _scratch(tmp_name)
		_make_conflict(repo, other_conflict=True)
		result, runtime_dir = _run(repo, tmp)
		out = result.stdout + result.stderr
		assert result.returncode == 0, out
		assert "outcome=merged reason=union" in out
		assert "consumer activation gate list union: 1 unmerged path(s) remain." in out
		assert "REGION_FELL_THROUGH" in out
		assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "ours", "no commit while other paths remain"
		staged = _git(repo, "ls-files", "-s", "--", GATES).stdout.split()
		assert staged[0] == "100644" and staged[2] == "0", staged
		assert (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").split() == ["other.txt"]


def test_union_block_placement_and_index_only_reads() -> None:
	text = _prepare_text()
	helper = text.index("_conflict_prepare_commit_deterministic_merge()\n{")
	gl_end = text.index("# <<< .gitleaksignore union")
	start = text.index("# >>> consumer activation gate list union (issue #12579)")
	end = text.index("# <<< consumer activation gate list union")
	assert helper < gl_end < start < end < text.index("# >>> additive pre-pass (issue #11513)")
	assert end < text.index("# >>> host-only take-base (issue #6748)")
	block = text[start:end]
	assert "CONFLICT_ACTIVATION_GATES_UNION_ENABLED-" in block
	assert 'git show ":2:${_cag_path}"' in block and 'git show ":3:${_cag_path}"' in block
	assert '< "${_cag_path}"' not in block and "cat .github/ai" not in block
	assert "python3 -I -B" in block


def test_review_support_staging_carries_validator_modules() -> None:
	# The union loads both modules from the staged SUPPORT_SCRIPTS_DIR only; a
	# module missing from the bundle turns every real run into validator_unavailable.
	text = (SCRIPTS_DIR / "stage_workflow_support.sh").read_text(encoding="utf-8")
	for name in ("consumer_activation_gates.py", "operator_step_issue.py"):
		pattern = r'(?m)^OPTIONAL_BOOTSTRAP_SCRIPTS="\$\{OPTIONAL_BOOTSTRAP_SCRIPTS\} ' + re.escape(name) + r'"$'
		assert re.search(pattern, text), name


def test_fixture_dump_matches_committed_format() -> None:
	if not SHIPPED_GATES.is_file():
		pytest.skip("gate list not present in this checkout")
	raw = SHIPPED_GATES.read_bytes()
	assert (json.dumps(json.loads(raw), indent=2, ensure_ascii=False) + "\n").encode("utf-8") == raw
