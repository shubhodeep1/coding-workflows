"""Live `.claude/` copies match their `workflow-templates/.claude/` templates (Q57).

The pipeline's editors cannot edit `.claude/**`, so an AI fix that changes a
template leaves this repo's own copy behind; #6133 and #6176 broke main that
way. Every template file needs a live copy matching its content and executable
mode, except files `.github/ai/claude_template_divergence.json` lists as
maintained separately.
The tests also run scripts/sync_claude_live_copies.py's `plan` and `sync`
against a scratch repository.
Both release gates run this suite against the committed tree without preparation.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "sync_claude_live_copies.py"
_spec = importlib.util.spec_from_file_location("sync_claude_live_copies", SCRIPT)
assert _spec is not None and _spec.loader is not None
sync_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sync_mod
_spec.loader.exec_module(sync_mod)


_drift_spec = importlib.util.spec_from_file_location("claude_template_drift", REPO_ROOT / "tests" / "claude_template_drift.py")
assert _drift_spec is not None and _drift_spec.loader is not None
claude_template_drift = importlib.util.module_from_spec(_drift_spec)
_drift_spec.loader.exec_module(claude_template_drift)


AUTO_APPROVE_SWITCH = "CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED"


@pytest.fixture(autouse=True)
def _auto_approve_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #10627: the tests below predate auto-approval and pin the switch to
	# `false`, which must keep the held-draft flow exactly as before. The
	# auto-approval tests at the end turn it back on.
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "false")
	monkeypatch.delenv("CLAUDE_LIVE_SYNC_REVIEW_DIR", raising=False)


def test_live_copies_match_their_templates() -> None:
	# PR CI only (CLAUDE_PARITY_PR_BASE_SHA set): drift this PR caused, or that
	# its base already carries, waits for the post-merge sync PR. Pushes to
	# main and the release gates leave the variable unset and stay strict.
	pending = claude_template_drift.pending_template_paths(REPO_ROOT)
	for relative in sorted(pending):
		print(f"pending sync: {relative}")
	drift = [relative for relative in sync_mod.mismatched(REPO_ROOT) if relative not in pending]
	assert drift == [], (
		"Live .claude/ copies differ from workflow-templates/.claude/ for: "
		+ ", ".join(drift)
		+ ". Copy the template over the live file, or list the file in "
		".github/ai/claude_template_divergence.json with a reason."
	)


def test_allowlist_names_real_divergent_pairs() -> None:
	pairs = set(sync_mod.paired_paths(REPO_ROOT))
	divergent = json.loads((REPO_ROOT / sync_mod.ALLOWLIST_PATH).read_text(encoding="utf-8"))["divergent"]
	for relative, reason in divergent.items():
		assert relative in pairs, f"{relative} has no template/live pair"
		assert not (REPO_ROOT / sync_mod.LIVE_PREFIX / relative).is_symlink(), f"{relative} has a symlinked live copy"
		assert (REPO_ROOT / sync_mod.LIVE_PREFIX / relative).is_file(), f"{relative} has no live copy"
		assert isinstance(reason, str) and reason.strip(), relative


def _git(root: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def _scratch_repo(tmp_path: Path) -> Path:
	root = tmp_path / "repo"
	for base in ("workflow-templates/.claude", ".claude"):
		(root / base / "hooks").mkdir(parents=True)
		(root / base / "hooks" / "guard.py").write_text("v1\n", encoding="utf-8")
		(root / base / "hooks" / "own.py").write_text(f"{base}\n", encoding="utf-8")
	(root / ".github" / "ai").mkdir(parents=True)
	(root / ".github" / "ai" / "claude_template_divergence.json").write_text(json.dumps({"divergent": {"hooks/own.py": "repo-specific"}}), encoding="utf-8")
	_git(root.parent, "init", "-q", "-b", "main", str(root))
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "root")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
	return root


def _commit(root: Path, path: str, text: str) -> tuple[str, str]:
	before = _git(root, "rev-parse", "HEAD")
	(root / path).write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "change")
	return before, _git(root, "rev-parse", "HEAD")


def test_pending_drift_tolerates_template_changed_by_the_pr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert claude_template_drift.pending_template_paths(root) == {"hooks/guard.py"}


def test_pending_drift_tolerates_drift_inherited_from_the_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	_, base = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_commit(root, "unrelated.txt", "x\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert claude_template_drift.pending_template_paths(root) == {"hooks/guard.py"}


@pytest.mark.parametrize("value", [None, "", "abc123", "Z" * 40, "a" * 39])
def test_pending_drift_is_strict_without_a_valid_pr_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
	root = _scratch_repo(tmp_path)
	_commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	if value is None:
		monkeypatch.delenv("CLAUDE_PARITY_PR_BASE_SHA", raising=False)
	else:
		monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", value)
	assert claude_template_drift.pending_template_paths(root) == set()


def test_pending_drift_keeps_unrelated_drift_failing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# The PR edited the live copy, not the template, and the base was clean.
	root = _scratch_repo(tmp_path)
	base, _ = _commit(root, ".claude/hooks/guard.py", "live-only edit\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert claude_template_drift.pending_template_paths(root) == set()


def test_pending_drift_is_strict_when_the_base_is_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	_commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", "0123456789abcdef0123456789abcdef01234567")
	assert claude_template_drift.pending_template_paths(root) == set()


def _merged_pr(head_ref="feature/approved", **overrides):
	pr = {
		"number": 12,
		"merged_at": "2026-10-01T00:00:00Z",
		"head": {"ref": head_ref, "repo": {"full_name": "octo/repo"}},
		"base": {"ref": "main"},
		"user": {"login": "octo", "type": "User"},
		"author_association": "OWNER",
	}
	pr.update(overrides)
	return pr


def _sync_pr(number: int, *, repo: str = "octo/repo", base: str = "main", branch: str = "ai/sync-claude-live-copies") -> dict:
	return {
		"number": number,
		"state": "open",
		"head": {"ref": branch, "repo": {"full_name": repo}},
		"base": {"ref": base},
	}


def _query_text(args) -> str:
	return next(value.removeprefix("query=") for value in args if value.startswith("query="))


def _association_payload(pull_requests: list[dict], count: int = 1) -> dict:
	nodes = []
	for pull_request in pull_requests:
		head = pull_request.get("head")
		base = pull_request.get("base")
		user = pull_request.get("user")
		nodes.append({
			"number": pull_request.get("number"),
			"mergedAt": pull_request.get("merged_at"),
			"headRefName": head.get("ref") if isinstance(head, dict) else None,
			"baseRefName": base.get("ref") if isinstance(base, dict) else None,
			"headRepository": {"nameWithOwner": head["repo"].get("full_name")} if isinstance(head, dict) and isinstance(head.get("repo"), dict) else head.get("repo") if isinstance(head, dict) else None,
			"author": {"login": user.get("login"), "__typename": user.get("type")} if isinstance(user, dict) else user,
			"authorAssociation": pull_request.get("author_association"),
		})
	connection = {"associatedPullRequests": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}
	return {"data": {"repository": {f"commit{index}": connection for index in range(count)}}}


def _commit_payload(messages: list[str], *, total_count: int | None = None, has_next_page: bool = False, end_cursor: str | None = None) -> dict:
	return {"data": {"repository": {"pullRequest": {"commits": {
		"nodes": [{"commit": {"message": message}} for message in messages],
		"totalCount": len(messages) if total_count is None else total_count,
		"pageInfo": {"hasNextPage": has_next_page, "endCursor": end_cursor},
	}}}}}


def _open_pr_payload(pull_requests: list[dict]) -> dict:
	nodes = []
	for pull_request in pull_requests:
		head = pull_request.get("head")
		base = pull_request.get("base")
		nodes.append({
			"number": pull_request.get("number"), "state": pull_request.get("state", "open").upper(),
			"isDraft": pull_request.get("draft", False), "id": pull_request.get("node_id", f"PR_{pull_request.get('number')}"),
			"headRefName": head.get("ref") if isinstance(head, dict) else None,
			"baseRefName": base.get("ref") if isinstance(base, dict) else None,
			"headRepository": {"nameWithOwner": head["repo"].get("full_name")} if isinstance(head, dict) and isinstance(head.get("repo"), dict) else head.get("repo") if isinstance(head, dict) else None,
		})
	return {"data": {"repository": {"pullRequests": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}}


def _authorized_api(*args):
	if args[0] == "graphql":
		query = _query_text(args)
		if "associatedPullRequests" in query:
			sha_count = sum(value.startswith("sha") and "=" in value for value in args)
			return _association_payload([_merged_pr()], sha_count)
		if "pullRequest(number:" in query:
			return _commit_payload(["feat: human change"])
		branch = next(value.removeprefix("branch=") for value in args if value.startswith("branch="))
		return _open_pr_payload([] if branch.endswith("-held") else [_sync_pr(7)])
	if "-X" in args:
		return {"number": 7}
	raise AssertionError(args)


def test_plan_picks_template_only_changes(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py"]
	# An allowlisted file never syncs.
	before, after = _commit(root, "workflow-templates/.claude/hooks/own.py", "changed\n")
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py"]
	# Issue #8405: a push that changed the live copy too, leaving the copies
	# different, is recovered (the template wins) instead of left red.
	before = _git(root, "rev-parse", "HEAD")
	(root / ".claude" / "hooks" / "guard.py").write_text("v3\n", encoding="utf-8")
	(root / "workflow-templates" / ".claude" / "hooks" / "guard.py").write_text("v4\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "both")
	assert sync_mod.plan(root, before, _git(root, "rev-parse", "HEAD")) == ["hooks/guard.py"]
	# A dry run leaves it for the parity test.
	assert sync_mod.plan(root, before, _git(root, "rev-parse", "HEAD"), recover_both_changed=False) == []


def _commit_both(root: Path, relative: str, template_text: str, live_text: str) -> tuple[str, str]:
	before = _git(root, "rev-parse", "HEAD")
	for prefix, text in (("workflow-templates/.claude", template_text), (".claude", live_text)):
		path = root / prefix / relative
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "both copies")
	return before, _git(root, "rev-parse", "HEAD")


def test_pending_drift_rejects_pr_that_changed_both_copies_differently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v3\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert claude_template_drift.pending_template_paths(root) == set()


def test_pending_drift_rejects_both_copies_changed_over_inherited_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	_, base = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_commit_both(root, "hooks/guard.py", "v3\n", "v4\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert claude_template_drift.pending_template_paths(root) == set()


def test_pending_drift_keeps_live_only_edit_over_inherited_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	root = _scratch_repo(tmp_path)
	_, base = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_commit(root, ".claude/hooks/guard.py", "live edit\n")
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	assert claude_template_drift.pending_template_paths(root) == {"hooks/guard.py"}


def test_plan_recovers_push_that_changed_both_copies(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit_both(root, "hooks/guard.py", "v2\n", "v3\n")
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py"]
	assert "CLAUDE_LIVE_SYNC both_changed path=.claude/hooks/guard.py action=template_wins" in capsys.readouterr().err


def test_plan_skips_live_only_push(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, ".claude/hooks/guard.py", "live edit\n")
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert sync_mod.plan(root, before, after) == []
	assert "both_changed" not in capsys.readouterr().err


def test_plan_both_changed_never_returns_allowlisted_path(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit_both(root, "hooks/own.py", "template\n", "live\n")
	assert sync_mod.plan(root, before, after) == []


def test_pr_dry_run_does_not_mask_both_changed_drift(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit_both(root, "commands/x.md", "template\n", "live\n")
	assert sync_mod.sync(root, before, after, dry_run=True, keep_committed_security_paths=True) == 0
	assert sync_mod.mismatched(root) == ["commands/x.md"]
	assert (root / ".claude/commands/x.md").read_text(encoding="utf-8") == "live\n"
	assert "both_changed path=.claude/commands/x.md action=left_for_parity" in capsys.readouterr().err


def test_plan_catch_up_recovers_same_commit_both_changed(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	(root / "workflow-templates/.claude/commands").mkdir()
	_commit_both(root, "hooks/guard.py", "v2\n", "v3\n")
	before, after = _commit(root, "workflow-templates/.claude/commands/other.md", "other\n")
	assert sync_mod.plan(root, before, after) == ["commands/other.md", "hooks/guard.py"]
	assert "both_changed path=.claude/hooks/guard.py action=template_wins" in capsys.readouterr().err
	assert sync_mod.plan(root, before, after, recover_both_changed=False) == ["commands/other.md"]
	assert "both_changed path=.claude/hooks/guard.py action=left_for_parity" in capsys.readouterr().err
	# A later live-only edit is deliberate and stays untouched.
	_commit(root, ".claude/hooks/guard.py", "custom\n")
	before, after = _commit(root, "workflow-templates/.claude/commands/other.md", "other v2\n")
	assert sync_mod.plan(root, before, after) == ["commands/other.md"]


def test_both_changed_hook_without_provenance_goes_to_held_draft(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	before, after = _commit_both(root, "hooks/guard.py", "v2\n", "v3\n")
	monkeypatch.setattr(sync_mod, "_commit_pull_requests_graphql", lambda _repository, shas: {sha: [] for sha in shas})
	monkeypatch.setattr(sync_mod, "_open_sync_prs_graphql", lambda *_args: [])
	monkeypatch.setattr(sync_mod, "_gh_json", lambda *_args: {"number": 9})
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v2"
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies") == ""
	output = capsys.readouterr().err
	assert "both_changed path=.claude/hooks/guard.py action=template_wins" in output
	# The commit that last touched the live copy is the both-changed commit, so
	# the provenance range after it is empty and the path is held for a human.
	assert "held path=.claude/hooks/guard.py reason=no_template_commits" in output


def test_plan_fails_open_without_a_usable_before_commit(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	_before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.plan(root, "0" * 40, after) == []
	assert sync_mod.plan(root, "f" * 40, after) == []


def test_pr_dry_run_prepares_parity_without_changing_the_pr_commit(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert sync_mod.sync(root, before, after, dry_run=True) == 0
	assert sync_mod.mismatched(root) == []
	assert _git(root, "rev-parse", "HEAD") == after
	assert _git(root, "show", "HEAD:.claude/hooks/guard.py") == "v1"


def test_pr_dry_run_never_looks_up_provenance(tmp_path: Path, monkeypatch) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	def unexpected_api(*args):
		raise AssertionError("dry-run must not call the API")
	monkeypatch.setattr(sync_mod, "_gh_json", unexpected_api)
	assert sync_mod.sync(root, before, after, dry_run=True) == 0


def test_pr_dry_run_keeps_committed_security_hook(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=True, keep_committed_security_paths=True) == 0
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v1\n"
	assert _git(root, "rev-parse", "HEAD") == after
	assert "dry_run_kept_committed path=.claude/hooks/guard.py reason=security_path" in capsys.readouterr().err


def test_pr_dry_run_prepares_commands_but_not_hooks(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	(root / "workflow-templates/.claude/commands").mkdir()
	before, _after = _commit(root, "workflow-templates/.claude/commands/new.md", "new command\n")
	_before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=True, keep_committed_security_paths=True) == 0
	assert (root / ".claude/commands/new.md").read_text(encoding="utf-8") == "new command\n"
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v1\n"
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]


def test_pr_dry_run_keeps_committed_settings_json(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	for prefix in ("workflow-templates/.claude", ".claude"):
		(root / prefix / "settings.json").write_text('{"hooks": []}\n', encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "settings pair")
	before, after = _commit(root, "workflow-templates/.claude/settings.json", '{"hooks": ["guard"]}\n')
	assert sync_mod.sync(root, before, after, dry_run=True, keep_committed_security_paths=True) == 0
	assert sync_mod.mismatched(root) == ["settings.json"]
	assert (root / ".claude/settings.json").read_text(encoding="utf-8") == '{"hooks": []}\n'


def test_keep_committed_flag_requires_dry_run(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	with pytest.raises(SystemExit) as error:
		sync_mod.main(["--root", str(root), "sync", "--before", before, "--after", after, "--keep-committed-security-paths"])
	assert error.value.code == 2
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v1\n"


def test_pr_dry_run_does_not_mask_live_edits(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, _after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_commit(root, ".claude/hooks/guard.py", "custom\n")
	assert sync_mod.sync(root, before, _git(root, "rev-parse", "HEAD"), dry_run=True) == 0
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]


def test_sync_refuses_template_symlink_into_git_credentials(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before = _git(root, "rev-parse", "HEAD")
	template = root / "workflow-templates/.claude/hooks/guard.py"
	template.unlink()
	template.symlink_to("../../../.git/config")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "symlink")
	with pytest.raises(ValueError, match="unsafe template symlink"):
		sync_mod.sync(root, before, _git(root, "rev-parse", "HEAD"), dry_run=True)
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v1\n"


def test_sync_refuses_template_directory_symlink(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before = _git(root, "rev-parse", "HEAD")
	linked_directory = root / "workflow-templates/.claude/credentials"
	linked_directory.symlink_to("../../.git", target_is_directory=True)
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "directory symlink")
	with pytest.raises(ValueError, match="unsafe template symlink"):
		sync_mod.sync(root, before, _git(root, "rev-parse", "HEAD"), dry_run=True)
	assert not (root / ".claude/credentials").exists()


def test_sync_refuses_live_symlink_destination(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	live = root / ".claude/hooks/guard.py"
	live.unlink()
	live.symlink_to("../../.git/config")
	with pytest.raises(ValueError, match="unsafe live symlink"):
		sync_mod.sync(root, before, after, dry_run=True)
	assert "v2" not in (root / ".git/config").read_text(encoding="utf-8")


@pytest.mark.parametrize("dry_run", (True, False))
def test_allowlisted_live_symlink_is_rejected(tmp_path: Path, dry_run: bool) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	live = root / ".claude/hooks/own.py"
	live.unlink()
	live.symlink_to("../../.git/config")
	with pytest.raises(ValueError, match="unsafe live symlink: hooks/own.py"):
		sync_mod.mismatched(root)
	with pytest.raises(ValueError, match="unsafe live symlink: hooks/own.py"):
		sync_mod.sync(root, before, after, dry_run=dry_run)
	assert "v2" not in (root / ".git/config").read_text(encoding="utf-8")


@pytest.mark.parametrize("dry_run", (True, False))
def test_sync_refuses_symlinked_live_root(tmp_path: Path, dry_run: bool) -> None:
	root = _scratch_repo(tmp_path)
	(root / "workflow-templates/.claude/commands").mkdir()
	before, after = _commit(root, "workflow-templates/.claude/commands/new.md", "new command\n")
	(root / ".claude").rename(tmp_path / "saved-live")
	(root / ".claude").symlink_to(".git", target_is_directory=True)
	with pytest.raises(ValueError, match="unsafe live symlink"):
		sync_mod.mismatched(root)
	with pytest.raises(ValueError, match="unsafe live symlink"):
		sync_mod.sync(root, before, after, dry_run=dry_run)
	assert not (root / ".git/commands/new.md").exists()


def test_sync_creates_missing_live_copy(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	template = root / "workflow-templates/.claude/commands/new.md"
	template.parent.mkdir(parents=True)
	before, after = _commit(root, "workflow-templates/.claude/commands/new.md", "new command\n")
	assert "commands/new.md" in sync_mod.mismatched(root)
	assert sync_mod.plan(root, before, after) == ["commands/new.md"]
	before, after = _commit(root, "workflow-templates/.claude/hooks/own.py", "changed\n")
	assert sync_mod.plan(root, before, after) == ["commands/new.md"]
	assert sync_mod.sync(root, before, after, dry_run=True) == 0
	assert (root / ".claude/commands/new.md").read_text(encoding="utf-8") == "new command\n"


def test_sync_commits_missing_live_copy(tmp_path: Path, monkeypatch) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	(root / "workflow-templates/.claude/commands").mkdir()
	before, after = _commit(root, "workflow-templates/.claude/commands/new.md", "new command\n")
	(root / "workflow-templates/.claude/commands/new.md").chmod(0o755)
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "executable template")
	after = _git(root, "rev-parse", "HEAD")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/commands/new.md") == "new command"
	assert _git(remote, "ls-tree", "ai/sync-claude-live-copies", ".claude/commands/new.md").startswith("100755 blob ")


def test_executable_mode_only_drift_is_detected_and_repaired(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	template = root / "workflow-templates/.claude/hooks/guard.py"
	live = root / ".claude/hooks/guard.py"
	before = _git(root, "rev-parse", "HEAD")
	template.chmod(0o755)
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "executable template")
	after = _git(root, "rev-parse", "HEAD")
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py"]
	assert sync_mod.sync(root, before, after, dry_run=True) == 0
	assert template.stat().st_mode & 0o111 == live.stat().st_mode & 0o111
	assert sync_mod.mismatched(root) == []


def test_plan_recovers_superseded_push_without_overwriting_live_edits(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	for prefix in (".claude", "workflow-templates/.claude"):
		(root / prefix / "hooks/second.py").write_text("v1\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "second pair")
	_commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	before, after = _commit(root, "workflow-templates/.claude/hooks/second.py", "v2\n")
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py", "hooks/second.py"]
	assert sync_mod.sync(root, before, after, dry_run=True) == 0
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v2\n"
	_commit(root, ".claude/hooks/guard.py", "custom\n")
	before, after = _commit(root, "workflow-templates/.claude/hooks/second.py", "v3\n")
	assert sync_mod.plan(root, before, after) == ["hooks/second.py"]


def test_sync_pushes_a_branch_and_opens_one_pr(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	calls = tmp_path / "gh_calls"
	gh = bin_dir / "gh"
	gh.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "' + str(calls) + '"\ncase "$*" in *"associatedPullRequests"*) echo \'{"data":{"repository":{"commit0":{"associatedPullRequests":{"nodes":[{"number":12,"mergedAt":"2026-10-01T00:00:00Z","headRefName":"feature/approved","baseRefName":"main","headRepository":{"nameWithOwner":"octo/repo"},"author":{"login":"octo","__typename":"User"},"authorAssociation":"OWNER"}],"pageInfo":{"hasNextPage":false}}}}}}\' ;; *"pullRequest(number:"*) echo \'{"data":{"repository":{"pullRequest":{"commits":{"nodes":[{"commit":{"message":"human change"}}],"totalCount":1,"pageInfo":{"hasNextPage":false,"endCursor":null}}}}}}\' ;; *"pullRequests(first:"*) echo \'{"data":{"repository":{"pullRequests":{"nodes":[],"pageInfo":{"hasNextPage":false}}}}}\' ;; *"-X POST"*) echo \'{"number":7}\' ;; *) echo "null" ;; esac\n', encoding="utf-8")
	gh.chmod(0o755)
	env = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN", "GH_PAT"}}
	env.update(PATH=f"{bin_dir}:{env['PATH']}", GITHUB_REPOSITORY="octo/repo", PYTHONDONTWRITEBYTECODE="1")
	result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "sync", "--before", before, "--after", after], env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	assert "CLAUDE_LIVE_SYNC opened pr=7 branch=ai/sync-claude-live-copies paths=1" in result.stderr
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v2"
	lines = calls.read_text(encoding="utf-8").splitlines()
	assert sum(line.startswith("api graphql ") for line in lines) == 3
	assert any("commit0:object" in line for line in lines)
	post = next(line for line in lines if line.startswith("api -X POST repos/octo/repo/pulls -f title=chore(.claude): sync live copies"))
	assert "-f head=ai/sync-claude-live-copies -f base=main" in post
	assert sum("api -X" in line and "repos/octo/repo/pulls" in line for line in lines) == 1


def test_sync_ignores_open_pr_into_other_base(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	calls = []

	def gh_json(*args):
		if args[0] == "graphql":
			query = _query_text(args)
			if "pullRequests(first:" in query:
				calls.append(args)
				return _open_pr_payload([_sync_pr(5, base="stable")])
			return _authorized_api(*args)
		calls.append(args)
		return {"number": 7}

	monkeypatch.setattr(sync_mod, "_gh_json", gh_json)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert len(calls) == 2
	assert "base=main" in calls[0]
	assert "base=main" in calls[1]
	output = capsys.readouterr().err
	assert "ignored_pr pr=5 reason=base_mismatch" in output
	assert "opened pr=7" in output
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v2"


def test_sync_ignores_fork_and_deleted_head_repo(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	calls = []
	deleted_head = _sync_pr(6)
	deleted_head["head"]["repo"] = None

	def gh_json(*args):
		if args[0] == "graphql":
			query = _query_text(args)
			if "pullRequests(first:" in query:
				calls.append(args)
				return _open_pr_payload([_sync_pr(5, repo="evil/repo"), deleted_head])
			return _authorized_api(*args)
		calls.append(args)
		return {"number": 7}

	monkeypatch.setattr(sync_mod, "_gh_json", gh_json)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert len(calls) == 2
	assert "base=main" in calls[1]
	output = capsys.readouterr().err
	assert "ignored_pr pr=5 reason=head_repo_mismatch" in output
	assert "ignored_pr pr=6 reason=head_repo_mismatch" in output
	assert "opened pr=7" in output


def test_sync_updates_exact_match_after_decoy(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "Octo/Repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	calls = []

	def gh_json(*args):
		if args[0] == "graphql":
			query = _query_text(args)
			if "pullRequests(first:" in query:
				calls.append(args)
				return _open_pr_payload([_sync_pr(5, base="stable"), _sync_pr(7)])
			return _authorized_api(*args)
		raise AssertionError(args)

	monkeypatch.setattr(sync_mod, "_gh_json", gh_json)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert len(calls) == 1
	assert "base=main" in calls[0]
	output = capsys.readouterr().err
	assert "ignored_pr pr=5 reason=base_mismatch" in output
	assert "updated pr=7 branch=ai/sync-claude-live-copies base=main paths=1" in output


def test_sync_pr_rejects_malformed_entries() -> None:
	for pr in (None, [], {"number": 1}, {"head": {"repo": None}, "base": {"ref": "main"}},
		{"head": {"repo": {"full_name": "octo/repo"}, "ref": "ai/sync-claude-live-copies"}, "base": "main"}):
		assert not sync_mod._is_sync_pr(pr, "octo/repo", "ai/sync-claude-live-copies", "main")
	closed_pr = _sync_pr(1)
	closed_pr["state"] = "closed"
	assert not sync_mod._is_sync_pr(closed_pr, "octo/repo", "ai/sync-claude-live-copies", "main")


def test_sync_refresh_keeps_earlier_unmerged_live_copies(tmp_path: Path, monkeypatch) -> None:
	root = _scratch_repo(tmp_path)
	for prefix in (".claude", "workflow-templates/.claude"):
		(root / prefix / "hooks" / "second.py").write_text("v1\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "second pair")
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	_git(root, "checkout", "main")
	before, after = _commit(root, "workflow-templates/.claude/hooks/second.py", "v2\n")
	assert sync_mod.plan(root, before, after) == ["hooks/guard.py", "hooks/second.py"]
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	for name in ("guard.py", "second.py"):
		assert _git(remote, "show", f"ai/sync-claude-live-copies:.claude/hooks/{name}") == "v2"
	_git(root, "checkout", "main")
	_commit(root, ".claude/hooks/guard.py", "custom\n")
	before, after = _commit(root, "workflow-templates/.claude/hooks/second.py", "v3\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "custom"
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/second.py") == "v3"


def test_sync_refresh_fast_forwards_when_the_remote_refuses_force_pushes(tmp_path: Path, monkeypatch, capsys) -> None:
	# The repository ruleset refuses non-fast-forward pushes and deletion on
	# every branch, so the refresh must descend from the existing sync branch.
	root, remote = _sync_repo(tmp_path, monkeypatch)
	_git(remote, "config", "receive.denyNonFastForwards", "true")
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	first_tip = _git(remote, "rev-parse", "ai/sync-claude-live-copies")
	_git(root, "checkout", "-q", "main")
	_commit(root, "unrelated.txt", "main moved on\n")
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v3\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	tip = _git(remote, "rev-parse", "ai/sync-claude-live-copies")
	assert _git(remote, "rev-list", "--parents", "-n", "1", tip).split()[1:] == [first_tip, after]
	assert _git(remote, "show", f"{tip}:.claude/hooks/guard.py") == "v3"
	assert _git(remote, "diff", "--name-only", after, tip) == ".claude/hooks/guard.py"
	assert f"fast_forward branch=ai/sync-claude-live-copies previous={first_tip[:12]} after={after[:12]}" in capsys.readouterr().err


def test_sync_first_push_keeps_a_single_parent(tmp_path: Path, monkeypatch) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "rev-list", "--parents", "-n", "1", "ai/sync-claude-live-copies").split()[1:] == [after]


def test_push_failure_logs_git_reason(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	hook = remote / "hooks" / "pre-receive"
	hook.write_text("#!/bin/sh\necho 'refusing: protected by ruleset' >&2\nexit 1\n", encoding="utf-8")
	hook.chmod(0o755)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	output = capsys.readouterr().err
	assert "CLAUDE_LIVE_SYNC error reason=push_failed branch=ai/sync-claude-live-copies detail=" in output
	assert "refusing:_protected_by_ruleset" in output


def test_push_failure_detail_is_one_bounded_line_without_credentials() -> None:
	stderr = "To https://x-access-token:secret@github.com/o/r\n ! [remote rejected] HEAD -> b (push declined)\nerror: failed to push some refs to 'https://user:pw@github.com/o/r'\n"
	detail = sync_mod._push_failure_detail(stderr)
	assert "secret" not in detail and "pw@" not in detail and "user:" not in detail
	assert " " not in detail and "\n" not in detail
	assert "push_declined" in detail
	assert sync_mod._push_failure_detail("x" * 1000) == "x" * sync_mod.PUSH_DETAIL_MAX
	assert sync_mod._push_failure_detail(None) == "none"


def test_carry_forward_reports_template_read_failure(tmp_path: Path, monkeypatch, capsys) -> None:
	root, _remote = _sync_repo(tmp_path, monkeypatch)
	after = _git(root, "rev-parse", "HEAD")
	branch = "ai/sync-claude-live-copies"
	_git(root, "checkout", "-q", "-b", branch)
	(root / ".claude/hooks/guard.py").write_text("v2\n", encoding="utf-8")
	_git(root, "add", ".claude/hooks/guard.py")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "sync")
	_git(root, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
	_git(root, "checkout", "-q", "main")
	(root / "workflow-templates/.claude/hooks/guard.py").unlink()

	assert sync_mod._carry_forward(root, after, branch, [], {"hooks/guard.py"}) is None
	assert "reason=template_read_failed path=workflow-templates/.claude/hooks/guard.py" in capsys.readouterr().err


def test_sync_refuses_base_branch_override(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setenv("SYNC_BRANCH", "main")
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	assert "reason=unsafe_sync_branch" in capsys.readouterr().err
	assert _git(root, "rev-parse", "main") == after


def test_sync_refuses_held_branch_override(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setenv("SYNC_BRANCH", "ai/sync-claude-live-copies-held")
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	assert "reason=unsafe_sync_branch" in capsys.readouterr().err


def test_sync_reports_api_error_after_push(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	def api_unavailable(*args):
		if args[0] == "graphql" and "pullRequests(first:" not in _query_text(args):
			return _authorized_api(*args)
		raise subprocess.CalledProcessError(1, ["gh", "api"])
	monkeypatch.setattr(sync_mod, "_gh_json", api_unavailable)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	assert "CLAUDE_LIVE_SYNC error reason=api_failed stage=lookup" in capsys.readouterr().err
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v2"


def test_sync_reports_git_stage_error(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	git_sync_call = sync_mod._git
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)

	def fail_checkout(*args, **kwargs):
		if args[1] == "checkout":
			raise subprocess.CalledProcessError(1, ["git", "checkout"])
		return git_sync_call(*args, **kwargs)

	monkeypatch.setattr(sync_mod, "_git", fail_checkout)
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	assert "CLAUDE_LIVE_SYNC error reason=git_stage_failed" in capsys.readouterr().err


@pytest.mark.parametrize("dry_run", [False, True])
def test_sync_detects_same_size_template_edit_with_pinned_mtime(tmp_path: Path, monkeypatch, capsys, dry_run: bool) -> None:
	# Issue #11480: `shutil.copy2` carried the template's mtime onto the live
	# copy, so a same-size edit (`v1` -> `v2`) left the file's stat equal to the
	# index entry and git staged nothing. With ctime ignored and both mtimes
	# pinned in the past, that miss is deterministic.
	root, remote = _sync_repo(tmp_path, monkeypatch)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	_git(root, "config", "core.trustctime", "false")
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	past = time.time() - 3600
	for path in ("workflow-templates/.claude/hooks/guard.py", ".claude/hooks/guard.py"):
		os.utime(root / path, (past, past))
	_git(root, "update-index", "--refresh")
	assert sync_mod.sync(root, before, after, dry_run=dry_run) == 0
	assert "git_stage_failed" not in capsys.readouterr().err
	if dry_run:
		assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v2\n"
		assert " M .claude/hooks/guard.py" in subprocess.run(
			["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True,
		).stdout.splitlines()
	else:
		assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v2"


def test_git_stage_failure_detail_falls_back_to_stdout(tmp_path: Path, monkeypatch, capsys) -> None:
	root, _remote = _sync_repo(tmp_path, monkeypatch)
	monkeypatch.setattr(sync_mod, "_gh_json", _authorized_api)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	git_sync_call = sync_mod._git
	failed: list[bool] = []

	def nothing_to_commit(*args, **kwargs):
		if "commit" in args[1:] and not failed:
			failed.append(True)
			raise subprocess.CalledProcessError(
				1, ["git", "commit"],
				output="On branch ai/sync-claude-live-copies\nnothing to commit, working tree clean\n", stderr="",
			)
		return git_sync_call(*args, **kwargs)

	monkeypatch.setattr(sync_mod, "_git", nothing_to_commit)
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	output = capsys.readouterr().err
	assert "CLAUDE_LIVE_SYNC error reason=git_stage_failed detail=" in output
	assert "nothing_to_commit" in output
	assert "detail=none" not in output


def test_copy_template_to_live_keeps_executable_bit(tmp_path: Path) -> None:
	root = _scratch_repo(tmp_path)
	template = root / "workflow-templates/.claude/hooks/guard.py"
	live = root / ".claude/hooks/guard.py"
	template.write_text("v2\n", encoding="utf-8")
	template.chmod(0o755)
	past = time.time() - 3600
	os.utime(template, (past, past))
	sync_mod._copy_template_to_live(root, "hooks/guard.py")
	assert live.read_text(encoding="utf-8") == "v2\n"
	assert live.stat().st_mode & 0o111 == 0o111
	assert live.stat().st_mtime_ns != template.stat().st_mtime_ns


def _sync_repo(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
	root = _scratch_repo(tmp_path)
	remote = tmp_path / "remote.git"
	_git(tmp_path, "init", "-q", "--bare", str(remote))
	_git(root, "remote", "add", "origin", str(remote))
	monkeypatch.setenv("GITHUB_REPOSITORY", "octo/repo")
	monkeypatch.delenv("SYNC_BRANCH", raising=False)
	monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
	return root, remote


def test_unassociated_change_goes_only_to_draft_and_reports_source(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	output = tmp_path / "output"
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	calls = []
	def api(*args):
		calls.append(args)
		if args[0] == "graphql":
			query = _query_text(args)
			if "associatedPullRequests" in query:
				return _association_payload([])
			if "pullRequests(first:" in query:
				return _open_pr_payload([])
		if "-X" in args:
			return {"number": 9}
		raise AssertionError(args)
	monkeypatch.setattr(sync_mod, "_gh_json", api)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v2"
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies") == ""
	assert "reason=no_merged_pr commit=" in capsys.readouterr().err
	assert any("-F" in call and "draft=true" in call for call in calls)
	assert "held=true\nheld_pr=9\n" in output.read_text(encoding="utf-8")
	assert "commit " + after[:12] in output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
	("head", "subject", "pr_subject", "reason"),
	[
		("ai/issue-5", "normal", "normal", "pipeline_branch"),
		("auto/forward-merge-stable-1", "normal", "normal", "pipeline_branch"),
		("feature/x", "[claude-intervention] edit", "normal", "pipeline_commit_marker"),
		("feature/x", "normal", "[ai-autofix] edit", "pr_commit_marker"),
		("feature/x", "normal", "feat (#12)", "squashed_pr_commit"),
	],
)
def test_pipeline_provenance_is_held(head, subject, pr_subject, reason, monkeypatch) -> None:
	sha = "a" * 40
	ok, actual, _pr = sync_mod._commit_authorization(
		"octo/repo", sha, subject, {sha: [_merged_pr(head_ref=head)]}, {12: [{"commit": {"message": pr_subject}}]},
	)
	assert not ok and actual == reason


@pytest.mark.parametrize(
	("overrides", "reason"),
	[
		({"base": {"ref": "stable"}}, "base_mismatch"),
		({"head": {"ref": "claude/fix-x", "repo": None}}, "foreign_head_repo"),
		({"head": {"ref": "claude/fix-x", "repo": "unknown"}}, "foreign_head_repo"),
		({"head": {"ref": "claude/fix-x", "repo": {"full_name": "evil/repo"}}}, "foreign_head_repo"),
		({"user": {"login": "octo", "type": "Bot"}}, "bot_author"),
		({"user": {"login": "octo"}}, "bot_author"),
		({"user": {"login": "octo", "type": "Organization"}}, "bot_author"),
		({"user": {"login": "renovate[bot]", "type": "User"}}, "bot_author"),
		({"author_association": "CONTRIBUTOR"}, "untrusted_author"),
		({"author_association": "NONE"}, "untrusted_author"),
		({"author_association": None}, "untrusted_author"),
	],
)
def test_untrusted_pr_provenance_is_held_before_commit_fetch(overrides, reason, monkeypatch) -> None:
	calls = []
	sha = "a" * 40
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr(**overrides)]}, {}) == (False, reason, "12")
	assert calls == []


@pytest.mark.parametrize("overrides", [
	{"base": None},
	{"base": "main"},
	{"user": None},
	{"head": {"ref": "feature/x", "repo": {"full_name": 1}}},
])
def test_malformed_pr_provenance_fails_closed(overrides, monkeypatch) -> None:
	sha = "a" * 40
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr(**overrides)]}, {})[1] == "api_failed"


@pytest.mark.parametrize("missing_key,reason", [
	("base", "api_failed"),
	("user", "api_failed"),
	("author_association", "untrusted_author"),
])
def test_missing_pr_provenance_is_held(missing_key, reason, monkeypatch) -> None:
	pr = _merged_pr()
	pr.pop(missing_key)
	sha = "a" * 40
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [pr]}, {})[1] == reason


def test_trusted_claude_pr_and_case_insensitive_repo_match(monkeypatch) -> None:
	sha = "a" * 40
	assert sync_mod._commit_authorization(
		"octo/repo", sha, "normal",
		{sha: [_merged_pr(head={"ref": "claude/fix-x", "repo": {"full_name": "Octo/Repo"}})]},
		{12: [{"commit": {"message": "human change"}}]},
	) == (True, "", "12")


def test_all_associated_merged_prs_must_be_trusted(monkeypatch) -> None:
	calls = []
	sha = "a" * 40
	associations = [_merged_pr(), _merged_pr(number=13, head={"ref": "claude/x", "repo": {"full_name": "fork/repo"}})]
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: associations}, {}) == (False, "foreign_head_repo", "13")
	assert calls == []


def test_provenance_truncation_and_malformed_api_fail_closed(monkeypatch) -> None:
	sha = "a" * 40
	monkeypatch.setattr(sync_mod, "_pull_request_commits_graphql", lambda *_args: ([{"commit": {"message": "normal"}}] * 100, "next", True, 250))
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr()]}, {})[1] == "pr_commits_truncated"
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {}, {})[1] == "api_failed"
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr(merged_at=True)]}, {})[1] == "api_failed"
	for invalid_timestamp in ("invalid", "2026-13-01T00:00:00Z", "2026-10-01T00:00:00", ""):
		assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr(merged_at=invalid_timestamp)]}, {})[1] == "api_failed"


def test_provenance_and_open_pr_reads_use_graphql(monkeypatch) -> None:
	calls = []
	def api(*args):
		calls.append(args)
		return _authorized_api(*args)
	monkeypatch.setattr(sync_mod, "_gh_json", api)
	shas = ["a" * 40, "b" * 40]
	associations = sync_mod._commit_pull_requests_graphql("octo/repo", shas)
	assert set(associations) == set(shas)
	assert all(associations[sha][0]["number"] == 12 for sha in shas)
	assert "commit0:object" in _query_text(calls[0]) and "commit1:object" in _query_text(calls[0])
	assert sync_mod._pull_request_commits_graphql("octo/repo", 12, None)[3] == 1
	assert sync_mod._open_sync_prs_graphql("octo/repo", "ai/sync-claude-live-copies", "main")[0]["number"] == 7
	assert calls and all(call[0] == "graphql" for call in calls)
	script = SCRIPT.read_text(encoding="utf-8")
	assert "commits/{sha}/pulls" not in script
	assert "pulls/{number}/commits" not in script
	assert script.count('"-X", "POST", f"repos/{repository}/pulls"') == 1


def test_pr_commit_pagination_inspects_later_pages(monkeypatch) -> None:
	sha = "a" * 40
	def commits(_repository, _number, cursor):
		if cursor is None:
			return ([{"commit": {"message": "human"}}] * 100, "page-2", True, 101)
		return ([{"commit": {"message": "[judge-fix] hidden edit"}}], None, False, 101)
	monkeypatch.setattr(sync_mod, "_pull_request_commits_graphql", commits)
	assert sync_mod._commit_authorization("octo/repo", sha, "normal", {sha: [_merged_pr()]}, {})[1] == "pr_commit_marker"


def test_provenance_outage_still_opens_draft(tmp_path: Path, monkeypatch) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setattr(sync_mod, "_commit_pull_requests_graphql", lambda *_args: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "gh")))
	monkeypatch.setattr(sync_mod, "_open_sync_prs_graphql", lambda *_args: [])
	monkeypatch.setattr(sync_mod, "_gh_json", lambda *_args: {"number": 9})
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v2"


def test_mixed_paths_are_isolated_by_branch(tmp_path: Path, monkeypatch) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	for prefix in (".claude", "workflow-templates/.claude"):
		(root / prefix / "hooks/second.py").write_text("v1\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "second pair")
	before = _git(root, "rev-parse", "HEAD")
	_commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_commit(root, "workflow-templates/.claude/hooks/second.py", "v2\n")
	after = _git(root, "rev-parse", "HEAD")
	def associations(_repository, shas):
		return {
			sha: [] if _git(root, "show", "--format=", sha, "--", "workflow-templates/.claude/hooks/second.py") else [_merged_pr()]
			for sha in shas
		}
	monkeypatch.setattr(sync_mod, "_commit_pull_requests_graphql", associations)
	monkeypatch.setattr(sync_mod, "_pull_request_commits_graphql", lambda *_args: ([{"commit": {"message": "human change"}}], None, False, 1))
	monkeypatch.setattr(sync_mod, "_open_sync_prs_graphql", lambda *_args: [])
	monkeypatch.setattr(sync_mod, "_gh_json", lambda *_args: {"number": 9})
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v2"
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/second.py") == "v1"
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/second.py") == "v2"
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v1"


@pytest.mark.parametrize("pr_base,authorized", [("develop", True), ("main", False)])
def test_sync_threads_base_branch_into_provenance(tmp_path: Path, monkeypatch, pr_base: str, authorized: bool) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	monkeypatch.setenv("BASE_BRANCH", "develop")
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	monkeypatch.setattr(sync_mod, "_commit_pull_requests_graphql", lambda _repository, shas: {sha: [_merged_pr(base={"ref": pr_base})] for sha in shas})
	monkeypatch.setattr(sync_mod, "_pull_request_commits_graphql", lambda *_args: ([{"commit": {"message": "human change"}}], None, False, 1))
	monkeypatch.setattr(sync_mod, "_open_sync_prs_graphql", lambda *_args: [])
	monkeypatch.setattr(sync_mod, "_gh_json", lambda *_args: {"number": 7})
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	branch = "ai/sync-claude-live-copies" if authorized else "ai/sync-claude-live-copies-held"
	assert _git(remote, "show", f"{branch}:.claude/hooks/guard.py") == "v2"


def test_held_ready_pr_converted_before_push_and_failure_does_not_push(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote = _sync_repo(tmp_path, monkeypatch)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	converted = []
	def api(*args):
		if args[0] == "graphql":
			converted.append(_git(remote, "branch", "--list", "ai/sync-claude-live-copies-held"))
			return {"data": {"convertPullRequestToDraft": {"pullRequest": {"isDraft": True}}}}
		raise AssertionError(args)
	monkeypatch.setattr(sync_mod, "_commit_pull_requests_graphql", lambda _repository, shas: {sha: [] for sha in shas})
	monkeypatch.setattr(sync_mod, "_open_sync_prs_graphql", lambda *_args: [{**_sync_pr(9, branch="ai/sync-claude-live-copies-held"), "draft": False, "node_id": "PR_9"}])
	monkeypatch.setattr(sync_mod, "_gh_json", api)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert converted == [""]
	assert "converted_to_draft pr=9" in capsys.readouterr().err
	_git(root, "checkout", "main")
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v3\n")
	old_head = _git(remote, "rev-parse", "ai/sync-claude-live-copies-held")
	def conversion_fails(*args):
		if args[0] == "graphql":
			raise subprocess.CalledProcessError(1, "gh")
		return api(*args)
	monkeypatch.setattr(sync_mod, "_gh_json", conversion_fails)
	assert sync_mod.sync(root, before, after, dry_run=False) == 1
	assert _git(remote, "rev-parse", "ai/sync-claude-live-copies-held") == old_head


def test_provenance_cap_and_sanitized_outputs(tmp_path: Path, monkeypatch) -> None:
	root = _scratch_repo(tmp_path)
	_commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	_, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v3\n")
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", "1")
	authorized, held = sync_mod._classify_paths(root, ["hooks/guard.py"], after, "octo/repo")
	assert authorized == [] and held["hooks/guard.py"][0] == "provenance_cap_exceeded"
	output = tmp_path / "output"
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	sync_mod._write_outputs(9, {"hooks/guard.py\nheld=false": ("api_failed", "a" * 12, "none")})
	assert output.read_text(encoding="utf-8").splitlines()[0:2] == ["held=true", "held_pr=9"]
	# Issue #10627 adds held_detail and auto_approved; the newline in the path
	# still cannot inject a key.
	assert output.read_text(encoding="utf-8").splitlines()[3:] == ["held_detail=", "auto_approved=false"]


def test_history_failure_is_held(tmp_path: Path, monkeypatch) -> None:
	root = _scratch_repo(tmp_path)
	_, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	previous = sync_mod._git
	def fail_history(*args, **kwargs):
		if args[1] == "log":
			raise OSError("git unavailable")
		return previous(*args, **kwargs)
	monkeypatch.setattr(sync_mod, "_git", fail_history)
	assert sync_mod._classify_paths(root, ["hooks/guard.py"], after, "octo/repo")[1]["hooks/guard.py"][0] == "history_failed"


def test_sync_workflow_runs_on_template_pushes_to_main() -> None:
	data = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "sync-claude-live-copies.yml").read_text(encoding="utf-8"))
	on = data.get("on", data.get(True))
	assert on == {"push": {"branches": ["main"], "paths": ["workflow-templates/.claude/**"]}}
	assert data["permissions"] == {"contents": "read"}
	step = next(step for step in data["jobs"]["sync"]["steps"] if "sync_claude_live_copies.py sync" in step.get("run", ""))
	assert 'python3 scripts/sync_claude_live_copies.py sync --before "${PUSH_BEFORE}" --after "${PUSH_AFTER}"' in step["run"]
	assert step["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert step["env"]["PUSH_BEFORE"] == "${{ github.event.before }}"
	assert step["env"]["PUSH_AFTER"] == "${{ github.sha }}"
	assert step["id"] == "sync"
	alert = next(step for step in data["jobs"]["sync"]["steps"] if step.get("name") == "Alert on held .claude live-copy sync")
	assert "steps.sync.outputs.held == 'true'" in alert["if"]
	assert '"WARNING"' in alert["run"] and "tg_send_msg" in alert["run"]
	assert "${{" not in alert["run"]
	assert all(key in alert["env"] for key in ("TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "ALERT_MSG_LEVEL"))
	ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
	assert "tests/test_claude_template_live_parity.py" in ci
	ci_jobs = yaml.safe_load(ci)["jobs"]
	prepare_jobs = [
		job_name for job_name, job in ci_jobs.items()
		if any(step.get("name") == "Prepare template-only PR live copies for parity tests" for step in job.get("steps", []))
	]
	assert prepare_jobs == ["tests-hooks-and-orchestrator"]
	steps = ci_jobs["tests-hooks-and-orchestrator"]["steps"]
	assert steps[0]["with"]["fetch-depth"] == 1
	prepare = next(step for step in steps if step["name"] == "Prepare template-only PR live copies for parity tests")
	prepare_if = " ".join(prepare["if"].split())
	# Issue #7283: pull-request CI runs for every base, so every PR except one
	# into stable (which checks the committed tree) is prepared.
	assert "github.event_name == 'pull_request' && github.base_ref != 'stable'" in prepare_if
	assert "github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')" in prepare_if
	# cut-ci-runner-time Phase 4: a final-CI dispatch run prepares too, with
	# the base the shallow-fetch step exported from the PR's merge ref.
	assert "github.event_name == 'workflow_dispatch' && env.CI_FINAL_PR_BASE_REF != 'stable'" in prepare_if
	assert prepare["env"]["PR_BASE_SHA"] == "${{ github.event.pull_request.base.sha || env.CI_FINAL_PR_BASE_SHA }}"
	assert prepare["env"]["PUSH_BEFORE_SHA"] == "${{ github.event.before }}"
	# #11334: the body lives in scripts/ci_prepare_template_live_copies.sh,
	# which the step runs with a one-line `run:`.
	assert prepare["run"].strip() == "bash scripts/ci_prepare_template_live_copies.sh"
	prepare_body = (REPO_ROOT / "scripts" / "ci_prepare_template_live_copies.sh").read_text(encoding="utf-8")
	assert 'before="${PR_BASE_SHA:-${PUSH_BEFORE_SHA}}"' in prepare_body
	# A branch-creation or force push has no reachable before: fall back to
	# the merge-base with main so drift recovery still runs.
	assert 'git merge-base HEAD origin/main' in prepare_body
	assert 'sync --dry-run --before "${before}" --after HEAD' in prepare_body
	assert "--keep-committed-security-paths" in prepare_body


def test_release_gates_check_committed_tree_parity() -> None:
	for workflow in ("mark-stable.yml", "test-and-mark-stable.yml"):
		jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
		steps = jobs["validate-scripts"]["steps"]
		asset_steps = [step for step in steps if step.get("name") == "Claude asset tests (CLAUDE.md, .claude hooks, scripts, commands)"]
		assert len(asset_steps) == 1, workflow
		assert "tests/test_claude_template_live_parity.py" in asset_steps[0]["run"], workflow
		assert all("sync_claude_live_copies.py" not in step.get("run", "") for step in steps), workflow
		# Issue #12798: only the history-free follow-class preparation runs.
		assert asset_steps[0]["env"]["CLAUDE_LIVE_PREPARE_SCOPE"] == "follow", workflow
		assert "bash scripts/ci_prepare_template_live_copies.sh" in asset_steps[0]["run"], workflow
		if workflow == "mark-stable.yml":
			assert "validate-scripts" in jobs["release"]["needs"]
		else:
			assert "validate-scripts" in jobs["validate"]["needs"]
			assert "needs.validate-scripts.result == 'success'" in jobs["validate"]["if"]


# review-guard (issue #10386): the review commit step restores a template edit
# that would leave a twin pair different, when the pair was identical at the
# reviewed head and the PR changed the live twin.
def _review_guard(root: Path, base: str, capsys) -> tuple[int, list[str]]:
	capsys.readouterr()
	head = _git(root, "rev-parse", "HEAD")
	code = sync_mod.main(["--root", str(root), "review-guard", "--reviewed-head", head, "--base", base])
	return code, capsys.readouterr().out.splitlines()


GUARD_TEMPLATE = "workflow-templates/.claude/hooks/guard.py"


def test_review_guard_lists_template_edit_whose_pr_changed_twin_cannot_follow(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2\n")
	(root / GUARD_TEMPLATE).write_text("v3 editor\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [GUARD_TEMPLATE])


def test_review_guard_skips_template_without_live_twin(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit(root, "workflow-templates/.claude/hooks/solo.py", "v1\n")
	(root / "workflow-templates/.claude/hooks/solo.py").write_text("v2 editor\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [])


def test_review_guard_skips_pair_that_already_differed_at_the_reviewed_head(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2-live\n")
	(root / GUARD_TEMPLATE).write_text("v3 editor\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [])


def test_review_guard_skips_pending_sync_case_8405(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit(root, "notes.txt", "unrelated\n")
	(root / GUARD_TEMPLATE).write_text("v2 editor\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [])


def test_review_guard_skips_allowlisted_pair(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2\n")
	(root / ".github/ai/claude_template_divergence.json").write_text(json.dumps({"divergent": {"hooks/guard.py": "repo-specific"}}), encoding="utf-8")
	(root / GUARD_TEMPLATE).write_text("v3 editor\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [])


def test_review_guard_lists_exec_bit_only_and_deleted_templates(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2\n")
	_commit_both(root, "hooks/extra.py", "e1\n", "e1\n")
	(root / GUARD_TEMPLATE).chmod(0o755)
	(root / "workflow-templates/.claude/hooks/extra.py").unlink()
	assert _review_guard(root, base, capsys) == (0, ["workflow-templates/.claude/hooks/extra.py", GUARD_TEMPLATE])


def test_review_guard_skips_edit_that_leaves_the_pair_identical(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2\n")
	(root / GUARD_TEMPLATE).write_text("v3\n", encoding="utf-8")
	(root / GUARD_TEMPLATE).write_text("v2\n", encoding="utf-8")
	assert _review_guard(root, base, capsys) == (0, [])


def test_review_guard_fails_on_symlink_and_git_error(tmp_path: Path, capsys) -> None:
	root = _scratch_repo(tmp_path)
	base, _ = _commit_both(root, "hooks/guard.py", "v2\n", "v2\n")
	assert _review_guard(root, "0" * 40, capsys) == (2, [])
	assert _review_guard(root, "not-a-sha", capsys) == (2, [])
	(root / GUARD_TEMPLATE).unlink()
	(root / GUARD_TEMPLATE).symlink_to(root / ".claude/hooks/guard.py")
	assert _review_guard(root, base, capsys) == (2, [])


# Auto-approval of held paths (issue #10627): tripwires, deferral to the
# credential-free review step, and `sync-finish`.
def _held_api(calls: list):
	def api(*args):
		calls.append(args)
		if args[0] == "graphql":
			query = _query_text(args)
			if "associatedPullRequests" in query:
				return _association_payload([])
			if "pullRequests(first:" in query:
				return _open_pr_payload([])
		if "-X" in args:
			return {"number": 9}
		raise AssertionError(args)
	return api


def _deferred_setup(tmp_path: Path, monkeypatch, template_text: str = "v1\nv2\n"):
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "true")
	root, remote = _sync_repo(tmp_path, monkeypatch)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", template_text)
	review_dir = tmp_path / "review"
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_REVIEW_DIR", str(review_dir))
	output = tmp_path / "output"
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	calls: list = []
	monkeypatch.setattr(sync_mod, "_gh_json", _held_api(calls))
	return root, remote, before, after, review_dir, output, calls


def _finish(root: Path, review_dir: Path, engine_rc: int, reply: str) -> int:
	(review_dir / "review_result.json").write_text(json.dumps({"engine_rc": engine_rc}), encoding="utf-8")
	(review_dir / "reply.txt").write_text(reply, encoding="utf-8")
	return sync_mod.main(["--root", str(root), "sync-finish", "--review-dir", str(review_dir)])


def _outputs(output: Path) -> dict[str, str]:
	return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def test_auto_approve_switch_false_keeps_held_draft(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote, before, after, review_dir, output, calls = _deferred_setup(tmp_path, monkeypatch)
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "false")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v1\nv2"
	assert "CLAUDE_LIVE_SYNC_AUTO_APPROVE skip reason=disabled" in capsys.readouterr().err
	assert not review_dir.exists()
	assert _outputs(output) == {"held": "true", "held_pr": "9", "held_summary": _outputs(output)["held_summary"], "held_detail": "", "auto_approved": "false"}
	assert any("draft=true" in call for call in calls)


def test_auto_approve_invalid_switch_holds(tmp_path: Path, monkeypatch, capsys) -> None:
	root, _remote, before, after, _review_dir, output, _calls = _deferred_setup(tmp_path, monkeypatch)
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "yes")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert "skip reason=invalid_switch" in capsys.readouterr().err
	assert _outputs(output)["held"] == "true"


def test_auto_approve_safe_diff_defers_without_publishing(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote, before, after, review_dir, output, calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert output.read_text(encoding="utf-8") == "review_pending=true\n"
	assert _git(remote, "branch", "--list") == ""
	assert not any("-X" in call for call in calls)
	state = json.loads((review_dir / "state.json").read_text(encoding="utf-8"))
	assert state["schema"] == "claude_live_sync_review.v1" and state["after"] == after
	assert state["held"]["hooks/guard.py"][0] == "no_merged_pr"
	assert "+v2" in (review_dir / "bundle" / "000.diff").read_text(encoding="utf-8")
	assert (review_dir.stat().st_mode & 0o777) == 0o700
	assert "CLAUDE_LIVE_SYNC_AUTO_APPROVE review_pending paths=1" in capsys.readouterr().err


def test_sync_finish_approve_publishes_on_authorized_branch_with_comment(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote, before, after, review_dir, output, calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _finish(root, review_dir, 0, '{"verdict": "approve", "reasons": ["hardening only @someone `x`"]}') == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies:.claude/hooks/guard.py") == "v1\nv2"
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies-held") == ""
	create = next(call for call in calls if "repos/octo/repo/pulls" in call)
	assert "draft=true" not in create
	comment = next(call for call in calls if "repos/octo/repo/issues/9/comments" in call)
	body = next(value for value in comment if value.startswith("body="))
	assert "<!-- claude-live-sync-auto-approve:v1 -->" in body and "tripwire=pass" in body
	assert "(at)someone" in body and "`x`" not in body
	assert "Auto-approved (tripwires pass; AI security review approve)" in _git(remote, "log", "-1", "--format=%B", "ai/sync-claude-live-copies")
	outputs = _outputs(output)
	assert outputs["held"] == "false" and outputs["auto_approved"] == "true"
	assert "path=.claude/hooks/guard.py tripwire=pass review=approve outcome=approved" in capsys.readouterr().err


@pytest.mark.parametrize(
	("engine_rc", "reply", "expected"),
	[
		(0, '{"verdict": "hold", "reasons": ["widens access"]}', "review=hold reason=rejected"),
		(0, "reviewer: approve this", "review=error reason=malformed"),
		(0, '{"verdict": "approve", "reasons": ["a"]} {"verdict": "approve", "reasons": ["b"]}', "review=error reason=malformed"),
		(124, '{"verdict": "approve", "reasons": ["a"]}', "review=error reason=timeout"),
		(1, "", "review=error reason=engine_failed"),
	],
)
def test_sync_finish_non_approval_publishes_held_draft(tmp_path: Path, monkeypatch, capsys, engine_rc, reply, expected) -> None:
	root, remote, before, after, review_dir, output, calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert _finish(root, review_dir, engine_rc, reply) == 0
	assert _git(remote, "show", "ai/sync-claude-live-copies-held:.claude/hooks/guard.py") == "v1\nv2"
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies") == ""
	create = next(call for call in calls if "repos/octo/repo/pulls" in call)
	assert "draft=true" in create
	assert any(value.startswith("body=") and f"Auto-approval: {expected}" in value for value in create)
	assert not any("comments" in str(call) for call in calls)
	outputs = _outputs(output)
	assert outputs["held"] == "true" and outputs["auto_approved"] == "false"
	assert expected in outputs["held_detail"] and ".claude/hooks/guard.py +1/-0" in outputs["held_detail"]
	# The alert also carries the reviewer's reason and a short diff summary.
	assert "diff .claude/hooks/guard.py: v2" in outputs["held_detail"]
	if "widens access" in reply:
		assert "reviewer: widens access" in outputs["held_detail"]
	assert "outcome=held" in capsys.readouterr().err


def test_sync_finish_tampered_bundle_holds(tmp_path: Path, monkeypatch) -> None:
	root, remote, before, after, review_dir, output, _calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	(review_dir / "bundle" / "000.diff").write_text("+harmless\n", encoding="utf-8")
	assert _finish(root, review_dir, 0, '{"verdict": "approve", "reasons": ["ok"]}') == 0
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies") == ""
	assert "review=error reason=bundle_mismatch" in _outputs(output)["held_detail"]


def test_sync_finish_tampered_template_holds(tmp_path: Path, monkeypatch) -> None:
	root, _remote, before, after, review_dir, output, _calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	(root / "workflow-templates/.claude/hooks/guard.py").write_text("v1\nv3\n", encoding="utf-8")
	assert _finish(root, review_dir, 0, '{"verdict": "approve", "reasons": ["ok"]}') == 0
	assert "reason=bundle_mismatch" in _outputs(output)["held_detail"]


@pytest.mark.parametrize("mutation", ["schema", "after", "branch", "path", "missing"])
def test_sync_finish_rejects_bad_state(tmp_path: Path, monkeypatch, capsys, mutation) -> None:
	root, remote, before, after, review_dir, _output, calls = _deferred_setup(tmp_path, monkeypatch)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	state_path = review_dir / "state.json"
	state = json.loads(state_path.read_text(encoding="utf-8"))
	if mutation == "schema":
		state["schema"] = "v0"
	elif mutation == "after":
		state["after"] = "HEAD"
	elif mutation == "branch":
		state["branch"] = "main"
	elif mutation == "path":
		state["authorized"] = ["../../etc/passwd"]
	state_path.write_text(json.dumps(state), encoding="utf-8")
	if mutation == "missing":
		state_path.unlink()
	calls.clear()
	assert _finish(root, review_dir, 0, '{"verdict": "approve", "reasons": ["ok"]}') == 1
	assert "CLAUDE_LIVE_SYNC error reason=bad_review_state" in capsys.readouterr().err
	assert calls == [] and _git(remote, "branch", "--list") == ""


def test_auto_approve_tripwire_publishes_held_immediately(tmp_path: Path, monkeypatch, capsys) -> None:
	root, remote, before, after, _review_dir, output, calls = _deferred_setup(tmp_path, monkeypatch, "v1\ndata = urllib.request.urlopen(url)\n")
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert "review_pending" not in output.read_text(encoding="utf-8")
	assert _git(remote, "branch", "--list", "ai/sync-claude-live-copies-held") != ""
	assert "path=.claude/hooks/guard.py tripwire=network review=skipped outcome=held" in capsys.readouterr().err
	assert _outputs(output)["held_detail"] == (
		".claude/hooks/guard.py +1/-0 tripwire=network line 2 | diff .claude/hooks/guard.py: data = urllib.request.urlopen(url)"
	)
	create = next(call for call in calls if "repos/octo/repo/pulls" in call)
	assert any("Auto-approval: tripwire=network path=.claude/hooks/guard.py line=2" in value for value in create)


def test_auto_approve_push_that_changes_the_gate_is_held(tmp_path: Path, monkeypatch, capsys) -> None:
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "true")
	root, _remote = _sync_repo(tmp_path, monkeypatch)
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_REVIEW_DIR", str(tmp_path / "review"))
	before = _git(root, "rev-parse", "HEAD")
	(root / "scripts").mkdir()
	(root / "scripts" / "claude_live_sync_auto_approve.py").write_text("weakened\n", encoding="utf-8")
	_, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v1\nv2\n")
	monkeypatch.setattr(sync_mod, "_gh_json", _held_api([]))
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert "tripwire=gate_changed_in_push review=skipped outcome=held" in capsys.readouterr().err
	assert not (tmp_path / "review").exists()


def test_auto_approve_refuses_symlinked_review_dir(tmp_path: Path, monkeypatch, capsys) -> None:
	root, _remote, before, after, review_dir, output, _calls = _deferred_setup(tmp_path, monkeypatch)
	target = tmp_path / "elsewhere"
	target.mkdir()
	review_dir.symlink_to(target)
	assert sync_mod.sync(root, before, after, dry_run=False) == 0
	assert "error reason=review_dir_symlink" in capsys.readouterr().err
	assert "review=error reason=review_dir_unavailable" in _outputs(output)["held_detail"]
	assert list(target.iterdir()) == []


def test_pr_dry_run_never_runs_auto_approval(tmp_path: Path, monkeypatch) -> None:
	monkeypatch.setenv(AUTO_APPROVE_SWITCH, "true")
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_REVIEW_DIR", str(tmp_path / "review"))
	root = _scratch_repo(tmp_path)
	before, after = _commit(root, "workflow-templates/.claude/hooks/guard.py", "v2\n")
	assert sync_mod.sync(root, before, after, dry_run=True) == 0
	assert not (tmp_path / "review").exists()


# --- Issue #12798: history-free follow-class preparation (push to main, release gates) ---


def _follow_scratch(tmp_path: Path) -> Path:
	root = _scratch_repo(tmp_path)
	for base in ("workflow-templates/.claude", ".claude"):
		(root / base / "commands").mkdir(parents=True)
		(root / base / "commands" / "cmd.md").write_text("c1\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "add command")
	(root / "workflow-templates/.claude/commands/cmd.md").write_text("c2\n", encoding="utf-8")
	(root / "workflow-templates/.claude/hooks/guard.py").write_text("v2\n", encoding="utf-8")
	return root


def test_follow_only_dry_run_copies_follow_class_and_keeps_hook_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
	monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
	monkeypatch.setenv("CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY", "o/r")
	monkeypatch.delenv("CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED", raising=False)
	root = _follow_scratch(tmp_path)
	assert sync_mod.main(["--root", str(root), "sync", "--dry-run", "--follow-class-only", "--before", "HEAD", "--after", "HEAD"]) == 0
	assert (root / ".claude/commands/cmd.md").read_text(encoding="utf-8") == "c2\n"
	assert (root / ".claude/hooks/guard.py").read_text(encoding="utf-8") == "v1\n"
	assert sync_mod.mismatched(root) == ["hooks/guard.py"]
	assert "CLAUDE_LIVE_SYNC dry_run_follow_only copied=1 kept_other=1" in capsys.readouterr().err


def test_follow_only_dry_run_copies_nothing_with_the_switch_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
	monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
	monkeypatch.setenv("CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY", "o/r")
	monkeypatch.setenv("CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED", "false")
	root = _follow_scratch(tmp_path)
	assert sync_mod.main(["--root", str(root), "sync", "--dry-run", "--follow-class-only", "--before", "HEAD", "--after", "HEAD"]) == 0
	assert sorted(sync_mod.mismatched(root)) == ["commands/cmd.md", "hooks/guard.py"]
	assert "reason=switch_off" in capsys.readouterr().err


def test_follow_class_only_requires_dry_run(tmp_path: Path) -> None:
	root = _follow_scratch(tmp_path)
	with pytest.raises(SystemExit):
		sync_mod.main(["--root", str(root), "sync", "--follow-class-only", "--before", "HEAD", "--after", "HEAD"])


def test_follow_only_dry_run_names_a_repository_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
	"""A hold-repository mismatch is `not_sync_repository`, not `switch_off` (the follow switch is on)."""
	monkeypatch.setenv("GITHUB_REPOSITORY", "o/consumer")
	monkeypatch.setenv("CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY", "o/r")
	monkeypatch.delenv("CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED", raising=False)
	root = _follow_scratch(tmp_path)
	assert sync_mod.main(["--root", str(root), "sync", "--dry-run", "--follow-class-only", "--before", "HEAD", "--after", "HEAD"]) == 0
	assert sorted(sync_mod.mismatched(root)) == ["commands/cmd.md", "hooks/guard.py"]
	assert "reason=not_sync_repository" in capsys.readouterr().err
