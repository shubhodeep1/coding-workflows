"""Pre-merge `.claude` live-copy hold (issue #10612).

A pipeline PR that changes only a `workflow-templates/.claude/` template passes
PR CI (template-ahead drift is tolerated there), then the post-merge sync holds
the copy-back for a person and `main` goes red on
`tests/test_claude_template_live_parity.py`. The hold moves that check before
the merge: scripts/sync_claude_live_copies.py `premerge-hold` decides (same
drift and provenance code as the sync), and scripts/pr_checks_lib.sh
`_claude_live_copy_premerge_hold` keeps the PR off the merge lease and, in
apply mode, posts the latch comment, `ai:needs-human` and the operator-step
entry.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "sync_claude_live_copies.py"
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
MERGE_TRAIN = REPO_ROOT / "scripts" / "review_merge_train.sh"
_spec = importlib.util.spec_from_file_location("sync_claude_live_copies_premerge", SCRIPT)
assert _spec is not None and _spec.loader is not None
sync_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sync_mod
_spec.loader.exec_module(sync_mod)

REPO = "o/r"
TEMPLATE = "workflow-templates/.claude/hooks/guard.py"
LIVE = ".claude/hooks/guard.py"


def _git_env() -> dict:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
	return env


def _git(root: Path, *args: str) -> str:
	return subprocess.run(
		["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
		cwd=root, capture_output=True, text=True, check=True, env=_git_env(),
	).stdout.strip()


def _repo(tmp_path: Path) -> Path:
	root = tmp_path / "repo"
	for base in ("workflow-templates/.claude", ".claude"):
		(root / base / "hooks").mkdir(parents=True)
		(root / base / "hooks" / "guard.py").write_text("v1\n", encoding="utf-8")
		(root / base / "hooks" / "other.py").write_text("o1\n", encoding="utf-8")
	(root / ".github" / "ai").mkdir(parents=True)
	(root / ".github" / "ai" / "claude_template_divergence.json").write_text(json.dumps({"divergent": {}}), encoding="utf-8")
	_git(tmp_path, "init", "-q", "-b", "main", str(root))
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	return root


def _commit(root: Path, changes: dict[str, str]) -> str:
	for path, text in changes.items():
		(root / path).write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "change")
	return _git(root, "rev-parse", "HEAD")


def _branch(root: Path, name: str) -> str:
	_git(root, "checkout", "-q", "-b", name)
	return _git(root, "rev-parse", "HEAD")


def _hold(root: Path, base: str, head: str, head_ref: str = "ai/issue-9", head_repo: str = REPO,
		author: tuple[str, str, str] = ("alice", "User", "MEMBER")) -> dict:
	return sync_mod.premerge_hold(str(root / ".git"), base, head, head_ref, head_repo, REPO, *author)


def test_pipeline_pr_that_changes_only_a_template_is_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	result = _hold(root, base, head)
	assert result == {"outcome": "held", "reason": "template_ahead_of_live_copy", "paths": ["hooks/guard.py"], "inherited": 0}
	# The temporary worktree is gone afterwards.
	assert "claude-live-copy-hold" not in _git(root, "worktree", "list")


def test_hold_clears_once_the_live_copy_is_pushed(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	_commit(root, {TEMPLATE: "v2\n"})
	head = _commit(root, {LIVE: "v2\n"})
	assert _hold(root, base, head) == {"outcome": "clear", "reason": "no_pr_caused_drift", "paths": [], "inherited": 0}


def test_non_pipeline_same_repo_branch_is_exempt_without_git(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v2\n"})
	assert _hold(root, base, head, head_ref="feature/x")["outcome"] == "exempt"
	assert _hold(root, base, head, head_ref="feature/x", head_repo="O/R")["outcome"] == "exempt"


def test_bot_untrusted_or_missing_author_is_held_like_the_post_merge_gate(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v2\n"})
	for author in (("dependabot[bot]", "Bot", "NONE"), ("app[bot]", "User", "MEMBER"), ("mallory", "User", "CONTRIBUTOR"), ("", "", "")):
		assert _hold(root, base, head, head_ref="feature/x", author=author)["outcome"] == "held", author


def test_marker_or_squashed_commit_on_a_same_repo_branch_is_held(tmp_path: Path) -> None:
	for subject in ("[ai-autofix] apply review fixes", "Port the hook (#123)"):
		case = tmp_path / str(abs(hash(subject)))
		case.mkdir()
		root = _repo(case)
		base = _git(root, "rev-parse", "HEAD")
		_branch(root, "feature/x")
		(root / TEMPLATE).write_text("v2\n", encoding="utf-8")
		_git(root, "add", "-A")
		_git(root, "commit", "-q", "-m", subject)
		head = _git(root, "rev-parse", "HEAD")
		assert _hold(root, base, head, head_ref="feature/x")["outcome"] == "held", subject


def test_template_commits_above_the_provenance_cap_are_held(tmp_path: Path, monkeypatch) -> None:
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", "2")
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	_commit(root, {TEMPLATE: "v2\n"})
	two = _commit(root, {TEMPLATE: "v3\n"})
	assert _hold(root, base, two, head_ref="feature/x")["outcome"] == "exempt"
	three = _commit(root, {TEMPLATE: "v4\n"})
	assert _hold(root, base, three, head_ref="feature/x")["outcome"] == "held"


def test_provenance_cap_counts_only_the_drifted_paths_template_commits(tmp_path: Path, monkeypatch) -> None:
	# The post-merge gate vouches only for the paths it syncs: template commits
	# on a path whose live copy the PR also updated do not count.
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", "2")
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	_commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n", ".claude/hooks/other.py": "o2\n"})
	_commit(root, {"workflow-templates/.claude/hooks/other.py": "o3\n", ".claude/hooks/other.py": "o3\n"})
	head = _commit(root, {TEMPLATE: "v2\n"})
	assert _hold(root, base, head, head_ref="feature/x") == {"outcome": "exempt", "reason": "authorized_branch", "paths": [], "inherited": 0}


def test_provenance_cap_counts_template_commits_already_on_the_base(tmp_path: Path, monkeypatch) -> None:
	# The post-merge `_template_commits` counts from the live copy's last
	# change, so template commits on the base since then count too: two on
	# the base plus one in the PR exceed a cap of 2.
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", "2")
	root = _repo(tmp_path)
	_commit(root, {TEMPLATE: "v2\n"})
	base = _commit(root, {TEMPLATE: "v3\n"})
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v4\n"})
	result = _hold(root, base, head, head_ref="feature/x")
	assert result["outcome"] == "held" and result["paths"] == ["hooks/guard.py"], result


def test_shallow_history_before_the_live_copy_change_is_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	_git(root, "commit", "-q", "--allow-empty", "-m", "main 1")
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v2\n"})
	shallow = tmp_path / "shallow.git"
	_git(tmp_path, "clone", "-q", "--bare", "--depth=2", "--branch", "feature/x", f"file://{root}", str(shallow))
	result = sync_mod.premerge_hold(str(shallow), base, head, "feature/x", REPO, REPO, "alice", "User", "MEMBER")
	assert result["outcome"] == "held" and result["reason"] == "provenance_history_shallow", result
	assert result["paths"] == ["hooks/guard.py"]


def test_new_template_without_a_live_copy_in_shallow_history_is_exempt(tmp_path: Path) -> None:
	# A template added after the shallow boundary is counted in full, so a
	# trusted branch adding a new hook is not held as provenance_history_shallow.
	root = _repo(tmp_path)
	_git(root, "commit", "-q", "--allow-empty", "-m", "main 1")
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	(root / "workflow-templates/.claude/hooks/new.py").write_text("n1\n", encoding="utf-8")
	head = _commit(root, {})
	shallow = tmp_path / "shallow.git"
	_git(tmp_path, "clone", "-q", "--bare", "--depth=2", "--branch", "feature/x", f"file://{root}", str(shallow))
	result = sync_mod.premerge_hold(str(shallow), base, head, "feature/x", REPO, REPO, "alice", "User", "MEMBER")
	assert result == {"outcome": "exempt", "reason": "authorized_branch", "paths": [], "inherited": 0}, result


def test_inherited_path_over_the_cap_does_not_hold_the_pr(tmp_path: Path, monkeypatch) -> None:
	# `_classify_paths` holds an over-cap path on its own and adds none of its
	# commits to the running set, so the PR's own path is still authorized.
	monkeypatch.setenv("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", "2")
	root = _repo(tmp_path)
	_commit(root, {TEMPLATE: "v2\n"})
	_commit(root, {TEMPLATE: "v3\n"})
	base = _commit(root, {TEMPLATE: "v4\n"})  # inherited drift with 3 commits
	_branch(root, "feature/x")
	head = _commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n"})
	assert _hold(root, base, head, head_ref="feature/x") == {"outcome": "exempt", "reason": "authorized_branch", "paths": [], "inherited": 1}


def test_pipeline_marker_in_the_title_is_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v2\n"})
	held = sync_mod.premerge_hold(str(root / ".git"), base, head, "feature/x", REPO, REPO, "alice", "User", "MEMBER", "[ai-autofix] port hook")
	assert held["outcome"] == "held"
	clean = sync_mod.premerge_hold(str(root / ".git"), base, head, "feature/x", REPO, REPO, "alice", "User", "MEMBER", "Port hook")
	assert clean["outcome"] == "exempt"


def test_held_paths_above_the_cap_report_how_many_were_left_out(tmp_path: Path, monkeypatch) -> None:
	monkeypatch.setattr(sync_mod, "PREMERGE_MAX_PATHS", 1)
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n", "workflow-templates/.claude/hooks/other.py": "o2\n"})
	result = _hold(root, base, head)
	assert result["outcome"] == "held" and result["paths"] == ["hooks/guard.py"] and result["omitted"] == 1


def test_foreign_head_repository_is_held_like_the_post_merge_gate(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "feature/x")
	head = _commit(root, {TEMPLATE: "v2\n"})
	assert _hold(root, base, head, head_ref="feature/x", head_repo="fork/r")["outcome"] == "held"
	assert _hold(root, base, head, head_ref="feature/x", head_repo="")["outcome"] == "held"


def test_both_copies_changed_identically_is_not_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n", LIVE: "v2\n"})
	assert _hold(root, base, head)["outcome"] == "clear"


def test_drift_inherited_from_the_base_only_counts(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _commit(root, {TEMPLATE: "v2\n"})  # main itself drifted (a held sync PR)
	_branch(root, "ai/issue-9")
	head = _commit(root, {
		"workflow-templates/.claude/hooks/other.py": "o2\n",
		".claude/hooks/other.py": "o2\n",
	})
	assert _hold(root, base, head) == {"outcome": "clear", "reason": "no_pr_caused_drift", "paths": [], "inherited": 1}


def test_no_template_change_is_clear_without_a_worktree(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {".github/ai/claude_template_divergence.json": json.dumps({"divergent": {}}) + "\n"})
	assert _hold(root, base, head)["reason"] == "no_template_change"


def test_missing_merge_base_is_an_error_exit_2(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	_git(root, "checkout", "-q", "--orphan", "unrelated")
	unrelated = _commit(root, {"README": "x\n"})
	proc = subprocess.run(
		[sys.executable, str(SCRIPT), "premerge-hold", "--git-dir", str(root / ".git"), "--base", unrelated, "--head", head,
		"--head-ref", "ai/issue-9", "--head-repo", REPO, "--repository", REPO],
		capture_output=True, text=True, env={**_git_env(), "PYTHONDONTWRITEBYTECODE": "1"}, check=False,
	)
	assert proc.returncode == 2
	assert json.loads(proc.stdout) == {"inherited": 0, "outcome": "error", "paths": [], "reason": "merge_base_unavailable"}
	assert "CLAUDE_LIVE_SYNC premerge_hold outcome=error reason=merge_base_unavailable" in proc.stderr


def test_symlinked_live_copy_fails_closed(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	(root / LIVE).unlink()
	(root / LIVE).symlink_to("/etc/hostname")
	head = _commit(root, {TEMPLATE: "v2\n"})
	result = _hold(root, base, head)
	assert result["outcome"] == "error" and result["reason"] == "drift_unavailable"


def test_cli_prints_held_json_and_exits_0(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	proc = subprocess.run(
		[sys.executable, str(SCRIPT), "premerge-hold", "--git-dir", str(root / ".git"), "--base", base, "--head", head,
		"--head-ref", "ai/issue-9", "--head-repo", REPO, "--repository", REPO],
		capture_output=True, text=True, env={**_git_env(), "PYTHONDONTWRITEBYTECODE": "1"}, check=False,
	)
	assert proc.returncode == 0, proc.stderr
	assert json.loads(proc.stdout)["paths"] == ["hooks/guard.py"]


def test_invalid_input_is_an_error() -> None:
	assert sync_mod.premerge_hold("/nonexistent", "a" * 40, "b" * 40, "ai/x", REPO, REPO)["reason"] == "invalid_input"
	assert sync_mod.premerge_hold("/", "a" * 40, "b" * 40, "ai/x y", REPO, REPO)["reason"] == "invalid_input"


def test_provenance_helpers_are_the_gate_rule() -> None:
	assert sync_mod.is_pipeline_head_ref("ai/issue-1") and sync_mod.is_pipeline_head_ref("orchestrator/p") and sync_mod.is_pipeline_head_ref("auto/x")
	assert not sync_mod.is_pipeline_head_ref("feature/ai/x")
	assert sync_mod.is_foreign_head_repo("fork/r", "o/r") and sync_mod.is_foreign_head_repo(None, "o/r")
	assert not sync_mod.is_foreign_head_repo("O/R", "o/r")
	source = SCRIPT.read_text(encoding="utf-8")
	authorization = source[source.index("def _commit_authorization("):source.index("def _classify_paths(")]
	assert "is_pipeline_head_ref(head[\"ref\"])" in authorization
	assert "is_foreign_head_repo(head_repo[\"full_name\"], repository)" in authorization
	assert "is_bot_author(user.get(\"type\"), user[\"login\"])" in authorization
	assert "is_untrusted_author(association)" in authorization
	assert "pr_commit_subject_refusal(pr_subject)" in authorization
	assert sync_mod.is_bot_author("Bot", "x") and sync_mod.is_bot_author("User", "x[bot]") and not sync_mod.is_bot_author("User", "x")
	assert sync_mod.is_untrusted_author("NONE") and not sync_mod.is_untrusted_author("OWNER")
	assert sync_mod.pr_commit_subject_refusal("[judge-fix] x") == "pr_commit_marker"
	assert sync_mod.pr_commit_subject_refusal("Fix (#12)") == "squashed_pr_commit"
	assert sync_mod.pr_commit_subject_refusal("Fix things") == ""


def test_pending_template_split_matches_pending_template_paths(tmp_path: Path, monkeypatch) -> None:
	spec = importlib.util.spec_from_file_location("claude_template_drift_premerge", REPO_ROOT / "tests" / "claude_template_drift.py")
	assert spec is not None and spec.loader is not None
	drift = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(drift)
	root = _repo(tmp_path)
	base = _commit(root, {TEMPLATE: "v2\n"})
	_commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n"})
	monkeypatch.setenv("CLAUDE_PARITY_PR_BASE_SHA", base)
	pr_caused, inherited = sync_mod.pending_template_split(root, base)
	assert pr_caused == {"hooks/other.py"} and inherited == {"hooks/guard.py"}
	assert drift.pending_template_paths(root) == pr_caused | inherited


# --- scripts/pr_checks_lib.sh -------------------------------------------------

FAKE_GH = textwrap.dedent(
	r'''
	#!/usr/bin/env python3
	import json, os, re, sys
	d = os.environ["FAKE_GH_DIR"]
	args = sys.argv[1:]
	with open(os.path.join(d, "calls.log"), "a", encoding="utf-8") as fh:
		fh.write(json.dumps(args) + "\n")
	def load(name, default):
		p = os.path.join(d, name)
		return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default
	if args[:1] == ["issue"] and "--add-label" in args:
		open(os.path.join(d, "writes.log"), "a").write("label " + args[args.index("--add-label") + 1] + "\n")
		sys.exit(0)
	if args[:2] == ["pr", "merge"] and "--disable-auto" in args:
		open(os.path.join(d, "writes.log"), "a").write("disable_auto\n")
		sys.exit(0)
	rest = [a for a in args[1:] if a != "--paginate"]
	if any(a.startswith("body=") for a in rest):
		if os.environ.get("FAKE_GH_FAIL_COMMENT_POST"):
			sys.exit(1)
		body = [a for a in rest if a.startswith("body=")][0][5:]
		open(os.path.join(d, "writes.log"), "a").write("comment\n")
		open(os.path.join(d, "comment.txt"), "w").write(body)
		print("{}")
		sys.exit(0)
	path = rest[0]
	if re.search(r"/pulls/\d+/reviews", path):
		if os.environ.get("FAKE_GH_FAIL_REVIEWS_READ"):
			sys.exit(1)
		print(json.dumps(load("reviews.json", [])))
		sys.exit(0)
	if re.search(r"/pulls/\d+$", path):
		print(json.dumps(load("pull.json", {})))
		sys.exit(0)
	if re.search(r"/issues/\d+/comments", path):
		if os.environ.get("FAKE_GH_FAIL_COMMENTS_READ"):
			sys.exit(1)
		print(json.dumps(load("comments.json", [])))
		sys.exit(0)
	sys.stderr.write("unexpected gh call %r\n" % (args,))
	sys.exit(2)
	'''
).lstrip()

FAKE_OPERATOR_STEP = textwrap.dedent(
	r'''
	#!/usr/bin/env python3
	import json, os, sys
	d = os.environ["FAKE_GH_DIR"]
	args = sys.argv[1:]
	steps = json.load(open(args[args.index("--steps-file") + 1]))
	open(os.path.join(d, "writes.log"), "a").write("operator_step " + args[args.index("--key") + 1] + "\n")
	json.dump(steps, open(os.path.join(d, "steps.json"), "w"))
	print("{}")
	'''
).lstrip()


def _origin(tmp_path: Path, *, pr_live_copy: bool = False) -> tuple[Path, str]:
	"""A file:// origin `o/r.git` with main and refs/pull/7/head; returns (server dir, head)."""
	root = _repo(tmp_path)
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	if pr_live_copy:
		head = _commit(root, {LIVE: "v2\n"})
	server = tmp_path / "server"
	(server / "o").mkdir(parents=True)
	_git(tmp_path, "clone", "-q", "--bare", str(root), str(server / "o" / "r.git"))
	_git(server / "o" / "r.git", "update-ref", "refs/pull/7/head", head)
	return server, head


def _run_lib(tmp_path: Path, body: str, *, server: Path | None, head: str, files: str = TEMPLATE,
		comments: list | None = None, env_extra: dict | None = None, with_helper: bool = True, reviews: list | None = None,
		auto_helpers: bool = False) -> dict:
	lib_dir = tmp_path / "lib"
	lib_dir.mkdir()
	shutil.copy(LIB, lib_dir / "pr_checks_lib.sh")
	if with_helper:
		shutil.copy(SCRIPT, lib_dir / "sync_claude_live_copies.py")
	if auto_helpers:
		# Issue #12257: staged next to the helper (stage_workflow_support.sh).
		for name in ("claude_live_sync_auto_approve.py", "comment_signature.py"):
			shutil.copy(REPO_ROOT / "scripts" / name, lib_dir / name)
	(lib_dir / "operator_step_issue.py").write_text(FAKE_OPERATOR_STEP, encoding="utf-8")
	fake_dir = tmp_path / "fake"
	fake_dir.mkdir()
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	(fake_dir / "pull.json").write_text(json.dumps({
		"state": "open", "head": {"sha": head, "ref": "ai/issue-9", "repo": {"full_name": REPO}},
		"base": {"ref": "main"}, "auto_merge": {"merge_method": "squash"}, "labels": [{"name": "ai:merge-lease-wait"}],
		"user": {"login": "alice", "type": "User"}, "author_association": "MEMBER",
	}), encoding="utf-8")
	(fake_dir / "comments.json").write_text(json.dumps(comments or []), encoding="utf-8")
	(fake_dir / "reviews.json").write_text(json.dumps(reviews or []), encoding="utf-8")
	script = tmp_path / "run.sh"
	script.write_text(
		f"source {str(lib_dir / 'pr_checks_lib.sh')!r}\n"
		"gh_retry() { \"$@\"; }\n"
		"_safe_gh_jq() { gh api \"$@\"; }\n"
		"set +e\n" + body,
		encoding="utf-8",
	)
	env = {**_git_env(), "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_DIR": str(fake_dir), "GITHUB_REPOSITORY": REPO,
		"GITHUB_SERVER_URL": f"file://{server}" if server else "file:///nonexistent", "RUNNER_TEMP": str(tmp_path),
		"PR_BASE_FRESHNESS_PR_PATHS_FOR": "7", "PR_BASE_FRESHNESS_PR_PATHS": files, "PYTHONDONTWRITEBYTECODE": "1",
		"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": REPO}
	env.pop("CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED", None)
	env.update(env_extra or {})
	proc = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=120, check=False)

	def lines(name: str) -> list[str]:
		p = fake_dir / name
		return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

	return {
		"stdout": proc.stdout, "stderr": proc.stderr, "writes": lines("writes.log"),
		"calls": [json.loads(line) for line in lines("calls.log")],
		"comment": (fake_dir / "comment.txt").read_text(encoding="utf-8") if (fake_dir / "comment.txt").exists() else "",
		"steps": json.loads((fake_dir / "steps.json").read_text()) if (fake_dir / "steps.json").exists() else None,
	}


HOLD_CALL = '_claude_live_copy_premerge_hold {mode} 7 {head} main; echo "rc=$? outcome=${{CLAUDE_LIVE_COPY_HOLD_OUTCOME}} reason=${{CLAUDE_LIVE_COPY_HOLD_REASON}} paths=${{CLAUDE_LIVE_COPY_HOLD_PATHS}}"\n'


def test_apply_mode_posts_comment_then_label_then_withdraws_auto_merge_and_files_the_operator_step(tmp_path: Path) -> None:
	server, head = _origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head)
	assert "rc=1 outcome=held reason=template_ahead_of_live_copy paths=hooks/guard.py" in result["stdout"], result["stderr"]
	# Auto-merge is withdrawn first, before any read that can fail.
	assert result["writes"] == ["disable_auto", "comment", "label ai:needs-human", "operator_step claude-live-copy-pr-7"]
	assert f"<!-- ai:claude-live-copy-premerge-hold:v1 pr=7 head={head} -->" in result["comment"]
	assert "copy `workflow-templates/.claude/hooks/guard.py` to `.claude/hooks/guard.py` on this PR branch after review" in result["comment"]
	assert result["steps"] == [{
		"title": "Copy .claude/hooks/guard.py on PR #7",
		"instructions": "copy `workflow-templates/.claude/hooks/guard.py` to `.claude/hooks/guard.py` on this PR branch after review",
	}]
	assert f"CLAUDE_LIVE_COPY_PREMERGE_HOLD pr=7 head={head[:12]} mode=apply paths=1 inherited=0 outcome=held reason=template_ahead_of_live_copy" in result["stderr"]
	# The private probe repository is removed.
	assert not list(tmp_path.glob("claude-live-copy-hold.*"))


def test_apply_writes_nothing_new_when_the_latch_for_this_head_exists(tmp_path: Path) -> None:
	server, head = _origin(tmp_path)
	latch = {"user": {"login": "pipeline"}, "author_association": "OWNER",
		"body": f"held\n\n<!-- ai:claude-live-copy-premerge-hold:v1 pr=7 head={head} -->"}
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head, comments=[latch])
	assert "rc=1 outcome=held" in result["stdout"]
	# No second comment or label; auto-merge that is still on is withdrawn
	# again (GitHub auto-merge bypasses the lease) and the keyed, idempotent
	# operator-step upsert re-runs in case it failed on the first tick.
	assert result["writes"] == ["disable_auto", "operator_step claude-live-copy-pr-7"]
	assert "outcome=already_applied reason=latch_present" in result["stderr"]
	# A second call in the same process is served from the cache.
	result2_body = HOLD_CALL.format(mode="apply", head=head) * 2
	shutil.rmtree(tmp_path / "lib")
	shutil.rmtree(tmp_path / "fake")
	shutil.rmtree(tmp_path / "bin")
	result2 = _run_lib(tmp_path, result2_body, server=server, head=head)
	assert result2["writes"].count("comment") == 1
	assert sum(1 for call in result2["calls"] if call[:2] == ["api", f"repos/{REPO}/pulls/7"]) == 1


def test_untrusted_latch_does_not_suppress_the_hold(tmp_path: Path) -> None:
	server, head = _origin(tmp_path)
	forged = {"user": {"login": "someone"}, "author_association": "NONE",
		"body": f"<!-- ai:claude-live-copy-premerge-hold:v1 pr=7 head={head} -->"}
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head, comments=[forged])
	assert result["writes"][:2] == ["disable_auto", "comment"]


def test_failed_comment_read_or_post_still_withdraws_auto_merge(tmp_path: Path) -> None:
	for name, flag in (("read", "FAKE_GH_FAIL_COMMENTS_READ"), ("post", "FAKE_GH_FAIL_COMMENT_POST")):
		case = tmp_path / name
		case.mkdir()
		server, head = _origin(case)
		result = _run_lib(case, HOLD_CALL.format(mode="apply", head=head), server=server, head=head, env_extra={flag: "1"})
		assert "rc=1 outcome=held" in result["stdout"], result["stderr"]
		# No label or operator step without the comment, but auto-merge is off.
		assert result["writes"] == ["disable_auto"], name


def test_apply_names_how_many_paths_were_left_out(tmp_path: Path) -> None:
	head = "c" * 40
	body = (
		'CLAUDE_LIVE_COPY_HOLD_PATHS="hooks/guard.py"; CLAUDE_LIVE_COPY_HOLD_OMITTED=3\n'
		f"_claude_live_copy_premerge_hold_apply 7 {head} false ''\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=head)
	assert "- and 3 more paths not listed here (this comment names at most 1)" in result["comment"]
	assert "lists every path" not in json.dumps(result["steps"])


def test_operator_step_overflow_names_the_rest_and_counts_the_omitted(tmp_path: Path) -> None:
	head = "c" * 40
	paths = "\n".join(f"hooks/h{index:02d}.py" for index in range(21))
	body = (
		f'CLAUDE_LIVE_COPY_HOLD_PATHS="{paths}"; CLAUDE_LIVE_COPY_HOLD_OMITTED=4\n'
		f"_claude_live_copy_premerge_hold_apply 7 {head} false ''\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=head)
	steps = result["steps"]
	assert len(steps) == 20
	assert steps[-1]["title"] == "Copy 6 more .claude live copies on PR #7"
	assert "`hooks/h19.py`, `hooks/h20.py`" in steps[-1]["instructions"]
	assert "And 4 more paths the hold comment on PR #7 counts but does not name" in steps[-1]["instructions"]


def test_check_mode_writes_nothing(tmp_path: Path) -> None:
	server, head = _origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="check", head=head), server=server, head=head)
	assert "rc=1 outcome=held" in result["stdout"]
	assert result["writes"] == []


def test_live_copy_pushed_clears(tmp_path: Path) -> None:
	server, head = _origin(tmp_path, pr_live_copy=True)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head,
		files=f"{TEMPLATE}\n{LIVE}")
	assert "rc=0 outcome=clear reason=no_pr_caused_drift" in result["stdout"], result["stderr"]
	assert result["writes"] == []


def test_switch_false_is_disabled_with_no_calls(tmp_path: Path) -> None:
	head = "c" * 40
	for value in ("false", "0", "off", "NO"):
		for sub in ("lib", "fake", "bin"):
			shutil.rmtree(tmp_path / sub, ignore_errors=True)
		result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=None, head=head,
			env_extra={"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": value})
		assert "rc=0 outcome=disabled" in result["stdout"]
		assert result["calls"] == []


def test_no_template_path_is_clear_without_a_pull_read(tmp_path: Path) -> None:
	head = "c" * 40
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=None, head=head, files="README.md\nscripts/x.sh")
	assert "rc=0 outcome=clear reason=no_template_change" in result["stdout"]
	assert result["calls"] == []


def test_unreadable_file_list_fails_open_like_the_lease(tmp_path: Path) -> None:
	head = "c" * 40
	body = (
		"_merge_lease_pr_paths() { echo READ >> \"${FAKE_GH_DIR}/reads.log\"; return 1; }\n"
		+ HOLD_CALL.format(mode="apply", head=head) + HOLD_CALL.format(mode="apply", head=head)
	)
	result = _run_lib(tmp_path, body, server=None, head=head)
	assert result["stdout"].count("rc=0 outcome=skipped reason=paths_unavailable") == 2
	# Not cached: the next call retries the read.
	assert (tmp_path / "fake" / "reads.log").read_text(encoding="utf-8").splitlines() == ["READ", "READ"]
	assert result["calls"] == [] and result["writes"] == []
	for sub in ("lib", "fake", "bin"):
		shutil.rmtree(tmp_path / sub)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=None, head=head, files="*")
	assert "rc=0 outcome=skipped reason=paths_unreadable" in result["stdout"]


def test_other_repositories_are_exempt_without_any_read(tmp_path: Path) -> None:
	head = "c" * 40
	body = "_merge_lease_pr_paths() { echo READ >> \"${FAKE_GH_DIR}/reads.log\"; return 1; }\n" + HOLD_CALL.format(mode="apply", head=head)
	result = _run_lib(tmp_path, body, server=None, head=head, env_extra={"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "shubhodeep1/coding-workflows"})
	assert "rc=0 outcome=exempt reason=not_sync_repository" in result["stdout"]
	assert result["calls"] == [] and not (tmp_path / "fake" / "reads.log").exists()


def test_base_far_ahead_of_the_fork_point_is_fetched_deeper(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	_git(root, "checkout", "-q", "main")
	for index in range(205):
		_git(root, "commit", "-q", "--allow-empty", "-m", f"main {index}")
	server = tmp_path / "server"
	(server / "o").mkdir(parents=True)
	_git(tmp_path, "clone", "-q", "--bare", str(root), str(server / "o" / "r.git"))
	_git(server / "o" / "r.git", "update-ref", "refs/pull/7/head", head)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="check", head=head), server=server, head=head)
	assert "rc=1 outcome=held reason=template_ahead_of_live_copy" in result["stdout"], result["stderr"]


def test_missing_helper_is_unknown(tmp_path: Path) -> None:
	server, head = _origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head, with_helper=False)
	assert "rc=2 outcome=unknown reason=helper_unavailable" in result["stdout"]
	assert result["writes"] == []


def test_fetch_failure_and_moved_head_are_unknown(tmp_path: Path) -> None:
	head = "c" * 40
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=None, head=head)
	assert "rc=2 outcome=unknown reason=fetch_failed" in result["stdout"]
	for sub in ("lib", "fake", "bin"):
		shutil.rmtree(tmp_path / sub)
	server, real_head = _origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head="d" * 40), server=server, head=real_head)
	assert "rc=2 outcome=unknown reason=head_moved" in result["stdout"]


def test_eligibility_maps_the_hold_to_lease_reasons(tmp_path: Path) -> None:
	body = (
		"_claude_live_copy_premerge_hold() { echo \"mode=$1\" >&2; return \"${HOLD_RC}\"; }\n"
		f"for rc in 1 2 0; do HOLD_RC=$rc; MERGE_LEASE_INELIGIBLE_REASON=x; _merge_lease_pr_eligible 7 {'a' * 40} title false main pipeline '' ''; "
		"echo \"rc=$rc eligible=$? reason=${MERGE_LEASE_INELIGIBLE_REASON}\"; done\n"
		"_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE=apply; HOLD_RC=1; _merge_lease_pr_eligible 7 " + "a" * 40 + " t false main pipeline '' ''\n"
		"_merge_lease_skip_reason_is_soft claude_live_copy_unknown && echo soft1\n"
		"_merge_lease_skip_reason_is_soft revoked_claude_live_copy_unknown && echo soft2\n"
		"_merge_lease_skip_reason_is_soft revoked_claude_live_copy_hold || echo hard\n"
	)
	result = _run_lib(tmp_path, body, server=None, head="a" * 40)
	assert "rc=1 eligible=1 reason=claude_live_copy_hold" in result["stdout"]
	assert "rc=2 eligible=1 reason=claude_live_copy_unknown" in result["stdout"]
	assert "mode=check" in result["stderr"] and "mode=apply" in result["stderr"]
	assert "soft1" in result["stdout"] and "soft2" in result["stdout"] and "hard" in result["stdout"]


def test_lease_gate_waits_labelled_before_reading_the_record(tmp_path: Path) -> None:
	body = (
		"_claude_live_copy_premerge_hold() { return \"${HOLD_RC}\"; }\n"
		"_merge_lease_label_wait() { echo \"labelled $1\"; }\n"
		"_merge_lease_read() { echo READ; return 1; }\n"
		"_merge_lease_metric() { :; }\n"
		"_merge_lease_cas_commit() { echo CAS; return 0; }\n"
		f"for rc in 1 2; do HOLD_RC=$rc; _merge_lease_gate 7 main {'a' * 40} update ready_first; "
		"echo \"gate=$? outcome=${MERGE_LEASE_OUTCOME} reason=${MERGE_LEASE_REASON} blocker=${MERGE_LEASE_BLOCKER}\"; done\n"
	)
	result = _run_lib(tmp_path, body, server=None, head="a" * 40, env_extra={"MERGE_LEASE_ENABLED": "true"})
	assert "gate=1 outcome=wait reason=claude_live_copy_hold blocker=" in result["stdout"], result["stderr"]
	assert "gate=1 outcome=wait reason=claude_live_copy_unknown blocker=" in result["stdout"]
	assert result["stdout"].count("labelled 7") == 2
	# Issue #10888: the record is read only after the label (to give back a
	# held slot); a failed read writes nothing and the PR still waits.
	lines = result["stdout"].splitlines()
	labelled = [index for index, line in enumerate(lines) if line == "labelled 7"]
	reads = [index for index, line in enumerate(lines) if line == "READ"]
	assert len(reads) == 2 and all(label < read for label, read in zip(labelled, reads)), lines
	assert "CAS" not in result["stdout"]
	assert "outcome=released" not in result["stdout"]


def test_final_ci_resume_drops_a_held_pr_and_defers_an_unknown_one() -> None:
	text = MERGE_TRAIN.read_text(encoding="utf-8")
	resume = text[text.index("_mt_final_ci_merge_resume()"):text.index("_mt_final_ci_pending_unlabel()")]
	hold = resume.index("_claude_live_copy_premerge_hold apply")
	assert resume.index("blocked_by_${resume_block_label}") < hold < resume.index("_pr_wait_for_required_checks")
	held_branch = resume[hold:resume.index("outcome=deferred reason=claude_live_copy_hold_unknown")]
	assert "_mt_final_ci_pending_unlabel" in held_branch
	assert "outcome=dropped reason=blocked_by_claude_live_copy_hold" in held_branch
	release = text[text.index("_mt_release() {"):]
	assert release.index('_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE="apply"') < release.index("_mt_merge_lease_tick \"${prs_json}\"") < release.index('_CLAUDE_LIVE_COPY_HOLD_ELIGIBLE_MODE="check"')


def test_switch_is_wired_into_every_lease_and_latch_env_block() -> None:
	switch = "CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED: ${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}"
	anchors = ("MERGE_LEASE_ENABLED: ${{ vars.", "NEEDS_HUMAN_HEAD_LATCH_AUTO_RELEASE_ENABLED: ${{ vars.")
	for name in ("orchestrate_poll.yml", "cancel_on_pr_close.yml", "review_autofix.yml"):
		lines = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8").splitlines()
		blocks = 0
		for index, line in enumerate(lines):
			if line.strip() != "env:":
				continue
			indent = len(line) - len(line.lstrip())
			block = []
			for following in lines[index + 1:]:
				if following.strip() and len(following) - len(following.lstrip()) <= indent:
					break
				block.append(following.strip())
			if any(entry.startswith(anchors) for entry in block):
				blocks += 1
				# Exactly one switch per env mapping (a duplicate key fails yamllint).
				assert block.count(switch) == 1, (name, index + 1)
		assert blocks, name
	for name in ("orchestrate_poll.yml", "cancel_on_pr_close.yml"):
		text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
		assert "for helper in review_merge_train.sh label_helpers.sh pr_checks_lib.sh; do" in text
		assert "for helper in sync_claude_live_copies.py operator_step_issue.py comment_signature.py claude_live_sync_auto_approve.py final_ci_overflow.sh ci_docs_only_paths.sh; do" in text
	assert "            scripts/sync_claude_live_copies.py\n" in (REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")


# --- Issue #10888: a lease holder parked by the hold gives back its slot ------

_FAR = 4000000000
_HEAD7 = "a" * 40
_HEAD8 = "b" * 40
_HEAD9 = "9" * 40

RELEASE_STUBS = (
	"_claude_live_copy_premerge_hold() { return \"${HOLD_RC}\"; }\n"
	"_merge_lease_label_wait() { echo \"labelled $1\"; }\n"
	"_merge_lease_metric() { echo \"METRIC $1 $5\"; }\n"
	"_merge_lease_read() {\n"
	"\techo READ\n"
	"\tMERGE_LEASE_SHA=" + "e" * 40 + "; MERGE_LEASE_TREE=" + "f" * 40 + "; MERGE_LEASE_STATE=held\n"
	"\tMERGE_LEASE_PR=\"${REC_PR}\"; MERGE_LEASE_HEAD=\"${REC_HEAD}\"; MERGE_LEASE_EXPIRES=" + str(_FAR) + "\n"
	"\tMERGE_LEASE_ACQUIRED=1796664250; MERGE_LEASE_UPDATED=1796664250; MERGE_LEASE_PATHS='*'\n"
	"\tMERGE_LEASE_SKIPS=\"${REC_SKIPS:-}\"; MERGE_LEASE_REDISPATCHED=\"\"; MERGE_LEASE_HOLDER_PATHS=\"\"\n"
	"\tMERGE_LEASE_HOLDER_ALL_ROWS=\"${REC_ROWS}\"; MERGE_LEASE_HOLDER_ROWS=\"${REC_ROWS}\"\n"
	"\tMERGE_LEASE_HOLDER_COUNT=$(printf '%s\\n' \"${REC_ROWS}\" | grep -c .)\n"
	"\treturn 0\n"
	"}\n"
	"_merge_lease_cas_commit() { echo CAS; printf '%s\\n' \"$2\" > \"${FAKE_GH_DIR}/cas.txt\"; return 0; }\n"
	"_gate() { HOLD_RC=$1; _merge_lease_gate 7 main " + _HEAD7 + " merge; "
	"echo \"gate=$? outcome=${MERGE_LEASE_OUTCOME} reason=${MERGE_LEASE_REASON} blocker=${MERGE_LEASE_BLOCKER:--} pr=${MERGE_LEASE_PR:--}\"; }\n"
	"_cas_skips() { sed -n 's/^skip=//p' \"${FAKE_GH_DIR}/cas.txt\"; }\n"
)


def _row(pr: int, head: str) -> str:
	return f"{pr} {head} {_FAR} 1796664250 1796664250"


def _release_env(**extra: str) -> dict:
	return {"MERGE_LEASE_ENABLED": "true", "MERGE_LEASE_REVOKE_ENABLED": "true", **extra}


def _cas(tmp_path: Path) -> str:
	path = tmp_path / "fake" / "cas.txt"
	return path.read_text(encoding="utf-8") if path.exists() else ""


def test_lease_gate_releases_a_holder_parked_by_the_hold(tmp_path: Path) -> None:
	for rc, reason in (("1", "claude_live_copy_hold"), ("2", "claude_live_copy_unknown")):
		case = tmp_path / rc
		case.mkdir()
		body = (
			f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS='{_row(7, _HEAD7)}'\n" + RELEASE_STUBS
			+ f"_gate {rc}\n"
			+ "echo \"hard=$(_merge_lease_skips_hard \"$(_cas_skips)\" | tr '\\n' ' ')\"\n"
			+ "echo \"soft=$(_merge_lease_skips_soft \"$(_cas_skips)\" | tr '\\n' ' ')\"\n"
		)
		result = _run_lib(case, body, server=None, head=_HEAD7, env_extra=_release_env())
		out = result["stdout"]
		# The gate still waits exactly as before, and keeps the wait values.
		assert f"gate=1 outcome=wait reason={reason} blocker=- pr=-" in out, (out, result["stderr"])
		assert f"MERGE_LEASE pr=7 base=main mode=merge outcome=wait reason={reason}" in out
		assert f"MERGE_LEASE pr=7 base=main mode=merge outcome=released reason={reason}" in out
		assert f"METRIC released {reason}" in out
		assert out.index("labelled 7") < out.index("READ") < out.index("CAS")
		message = _cas(case)
		assert "state=released" in message and "pr=7" in message
		# No skip entry: the tick reaches the still-labelled PR as a waiter and
		# its apply-mode eligibility re-runs the hold (visible hold, or a
		# re-grant once an unknown result clears, judge_decision included).
		assert "skip=" not in message, message
		assert "hard=" in out.splitlines() and "soft=" in out.splitlines(), out


def test_lease_gate_releases_one_row_of_a_multi_holder_record(tmp_path: Path) -> None:
	body = (
		f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS=$'{_row(7, _HEAD7)}\\n{_row(8, _HEAD8)}'\n" + RELEASE_STUBS + "_gate 1\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	assert "gate=1 outcome=wait reason=claude_live_copy_hold" in result["stdout"], result["stderr"]
	assert "outcome=released reason=claude_live_copy_hold" in result["stdout"]
	message = _cas(tmp_path)
	# PR 8 stays the (now only) holder; PR 7's row is gone and its head parked.
	assert "state=held" in message and "\npr=8\n" in message and f"\nhead={_HEAD8}\n" in message
	assert "pr=7\n" not in message and "holder=7 " not in message
	assert "skip=" not in message


def test_lease_gate_hold_leaves_a_record_it_does_not_hold_untouched(tmp_path: Path) -> None:
	for name, env in (("not_holder", _release_env()), ("revoke_off", _release_env(MERGE_LEASE_REVOKE_ENABLED="false"))):
		case = tmp_path / name
		case.mkdir()
		rows = _row(9, _HEAD9) if name == "not_holder" else _row(7, _HEAD7)
		rec_pr = "9" if name == "not_holder" else "7"
		body = f"REC_PR={rec_pr}; REC_HEAD={_HEAD9}; REC_ROWS='{rows}'\n" + RELEASE_STUBS + "_gate 1\n_gate 2\n"
		result = _run_lib(case, body, server=None, head=_HEAD7, env_extra=env)
		out = result["stdout"]
		assert "gate=1 outcome=wait reason=claude_live_copy_hold blocker=- pr=-" in out, (name, out, result["stderr"])
		assert "gate=1 outcome=wait reason=claude_live_copy_unknown blocker=- pr=-" in out
		assert out.count("labelled 7") == 2
		assert "CAS" not in out and "outcome=released" not in out and _cas(case) == ""


def test_lease_gate_release_retries_a_lost_compare_and_swap_once(tmp_path: Path) -> None:
	body = (
		f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS='{_row(7, _HEAD7)}'\n" + RELEASE_STUBS
		+ "CAS_RC_FILE=\"${FAKE_GH_DIR}/cas_rc\"; echo 3 > \"${CAS_RC_FILE}\"\n"
		+ "_merge_lease_cas_commit() { local rc; rc=\"$(cat \"${CAS_RC_FILE}\")\"; echo 0 > \"${CAS_RC_FILE}\"; echo CAS; return \"${rc}\"; }\n"
		+ "_gate 2\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	out = result["stdout"]
	assert out.count("READ") == 2 and out.count("CAS") == 2, out
	assert out.count("outcome=released reason=claude_live_copy_unknown") == 1
	assert "gate=1 outcome=wait reason=claude_live_copy_unknown" in out


def test_lease_gate_release_leaves_a_row_reacquired_during_the_retry(tmp_path: Path) -> None:
	# The compare-and-swap is lost, and the re-read shows PR 7 holding again
	# on a newer head (another run re-acquired): that row stays.
	body = (
		f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS='{_row(7, _HEAD7)}'\n" + RELEASE_STUBS
		+ "_merge_lease_cas_commit() { echo CAS; REC_ROWS='" + _row(7, _HEAD8) + "'; return 3; }\n"
		+ "_gate 1\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	out = result["stdout"]
	assert out.count("READ") == 2 and out.count("CAS") == 1, out
	assert "outcome=released" not in out and "Could not release" not in out
	assert "gate=1 outcome=wait reason=claude_live_copy_hold blocker=- pr=-" in out


def test_lease_gate_head_moved_does_not_release(tmp_path: Path) -> None:
	# A head_moved result means a newer push owns the PR: no record read.
	body = (
		f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS='{_row(7, _HEAD7)}'\n" + RELEASE_STUBS
		+ "_claude_live_copy_premerge_hold() { CLAUDE_LIVE_COPY_HOLD_REASON=head_moved; return 2; }\n"
		+ "_gate 2\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	out = result["stdout"]
	assert "gate=1 outcome=wait reason=claude_live_copy_unknown blocker=- pr=-" in out, (out, result["stderr"])
	assert "labelled 7" in out
	assert "READ" not in out and "CAS" not in out and "outcome=released" not in out



def test_lease_gate_release_drops_the_holders_own_unpark_marker(tmp_path: Path) -> None:
	# A holder re-granted on the same head carries its hard `_unparked` marker
	# (issue #10044). Kept, the tick would pass the still-labelled head over as
	# skip_head_unchanged before its apply-mode re-check; other PRs' entries stay.
	for name, rows in (("single", f"'{_row(7, _HEAD7)}'"), ("multi", f"$'{_row(7, _HEAD7)}\\n{_row(8, _HEAD8)}'")):
		case = tmp_path / name
		case.mkdir()
		body = (
			f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS={rows}\n"
			f"REC_SKIPS=$'7:{_HEAD7}:revoked_idle_unparked\\n9:{_HEAD9}:revoked_draft'\n" + RELEASE_STUBS + "_gate 2\n"
			+ "echo \"hard=$(_merge_lease_skips_hard \"$(_cas_skips)\" | tr '\\n' ' ')\"\n"
		)
		result = _run_lib(case, body, server=None, head=_HEAD7, env_extra=_release_env())
		out = result["stdout"]
		assert "outcome=released reason=claude_live_copy_unknown" in out, (name, out, result["stderr"])
		message = _cas(case)
		assert "skip=7:" not in message, (name, message)
		assert f"skip=9:{_HEAD9}:revoked_draft" in message, (name, message)
		assert f"hard=9:{_HEAD9}:revoked_draft " in out.splitlines(), (name, out)


def test_lease_gate_keeps_the_slot_when_the_wait_label_fails(tmp_path: Path) -> None:
	# Without the label the tick would see neither a holder nor a waiter: the
	# PR keeps its row, and the tick's holder path still recovers it.
	body = (
		f"REC_PR=7; REC_HEAD={_HEAD7}; REC_ROWS='{_row(7, _HEAD7)}'\n" + RELEASE_STUBS
		+ "_merge_lease_label_wait() { echo \"label_failed $1\"; return 1; }\n"
		+ "_gate 1\n_gate 2\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	out = result["stdout"]
	assert "gate=1 outcome=wait reason=claude_live_copy_hold blocker=- pr=-" in out, (out, result["stderr"])
	assert "gate=1 outcome=wait reason=claude_live_copy_unknown blocker=- pr=-" in out
	assert out.count("label_failed 7") == 2
	assert "READ" not in out and "CAS" not in out and "outcome=released" not in out


def test_label_wait_reports_a_failed_post(tmp_path: Path) -> None:
	body = (
		"gh_retry() { return 1; }\n"
		"_merge_lease_label_wait 7; echo \"label_rc=$?\"\n"
		"gh_retry() { return 0; }\n"
		"_merge_lease_label_wait 7; echo \"label_rc=$?\"\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7)
	out = result["stdout"]
	assert "outcome=label_failed" in out and "label_rc=1" in out and "label_rc=0" in out, (out, result["stderr"])


def test_lease_gate_hold_seeds_a_missing_lease_record_so_the_tick_reaches_the_waiter(tmp_path: Path) -> None:
	# Issue #10888 step 3: the merge-train tick lists only existing lease refs,
	# so a labelled waiter on a base with no `refs/merge-lease/<base>` would
	# never be re-checked. The gate seeds an empty released record (no holder,
	# no skip entry); a lost create race or a failed write changes nothing else.
	no_ref_read = (
		"_merge_lease_read() { echo READ; MERGE_LEASE_SHA=''; MERGE_LEASE_TREE=''; MERGE_LEASE_STATE=''; MERGE_LEASE_PR='';"
		" MERGE_LEASE_HEAD=''; MERGE_LEASE_SKIPS=''; MERGE_LEASE_REDISPATCHED=''; MERGE_LEASE_HOLDER_ALL_ROWS='';"
		" MERGE_LEASE_HOLDER_ROWS=''; MERGE_LEASE_HOLDER_COUNT=0; return 2; }\n"
	)
	for name, cas_rc, env in (("seeded", "0", _release_env()), ("lost_race", "3", _release_env()), ("failed", "1", _release_env()),
			("revoke_off", "0", _release_env(MERGE_LEASE_REVOKE_ENABLED="false"))):
		case = tmp_path / name
		case.mkdir()
		body = (
			"REC_PR=; REC_HEAD=; REC_ROWS=''\n" + RELEASE_STUBS + no_ref_read
			+ "_merge_lease_cas_commit() { echo CAS; printf '%s\\n' \"$2\" > \"${FAKE_GH_DIR}/cas.txt\"; return " + cas_rc + "; }\n"
			+ "_gate 2\n"
		)
		result = _run_lib(case, body, server=None, head=_HEAD7, env_extra=env)
		out = result["stdout"]
		assert "gate=1 outcome=wait reason=claude_live_copy_unknown blocker=- pr=-" in out, (name, out, result["stderr"])
		assert "outcome=released" not in out, (name, out)
		if name == "revoke_off":
			assert "READ" not in out and "CAS" not in out and "outcome=seeded" not in out, (name, out)
			continue
		assert out.index("labelled 7") < out.index("READ") < out.index("CAS"), (name, out)
		message = _cas(case)
		assert "state=released" in message and "\npr=\n" in message and "skip=" not in message, (name, message)
		seeded = "MERGE_LEASE pr=7 base=main mode=merge outcome=seeded reason=claude_live_copy_unknown holder=- blocker=-"
		assert (seeded in out) == (name == "seeded"), (name, out)
		assert ("METRIC seeded claude_live_copy_unknown" in out) == (name == "seeded"), (name, out)
		assert ("Could not create the merge lease record on main" in out) == (name == "failed"), (name, out)
		# A failed write (not a lost race) is tried once more after a re-read.
		assert out.count("READ") == out.count("CAS") == (2 if name == "failed" else 1), (name, out)
		assert out.count("Could not create the merge lease record") <= 1, (name, out)


def test_lease_gate_hold_seed_retries_a_failed_write_once(tmp_path: Path) -> None:
	# A transient write error on the only seed attempt would leave the labelled
	# waiter unreachable (no lease ref for the tick, the sweep skips the label).
	body = (
		"REC_PR=; REC_HEAD=; REC_ROWS=''\n" + RELEASE_STUBS
		+ "_merge_lease_read() { echo READ; MERGE_LEASE_SHA=''; MERGE_LEASE_TREE=''; MERGE_LEASE_STATE=''; MERGE_LEASE_PR='';"
		" MERGE_LEASE_HEAD=''; MERGE_LEASE_SKIPS=''; MERGE_LEASE_REDISPATCHED=''; MERGE_LEASE_HOLDER_ALL_ROWS='';"
		" MERGE_LEASE_HOLDER_ROWS=''; MERGE_LEASE_HOLDER_COUNT=0; return 2; }\n"
		+ "CAS_RC_FILE=\"${FAKE_GH_DIR}/cas_rc\"; echo 1 > \"${CAS_RC_FILE}\"\n"
		+ "_merge_lease_cas_commit() { local rc; rc=\"$(cat \"${CAS_RC_FILE}\")\"; echo 0 > \"${CAS_RC_FILE}\"; echo CAS;"
		" printf '%s\\n' \"$2\" > \"${FAKE_GH_DIR}/cas.txt\"; return \"${rc}\"; }\n"
		+ "_gate 1\n"
	)
	result = _run_lib(tmp_path, body, server=None, head=_HEAD7, env_extra=_release_env())
	out = result["stdout"]
	assert "gate=1 outcome=wait reason=claude_live_copy_hold blocker=- pr=-" in out, (out, result["stderr"])
	assert out.count("READ") == 2 and out.count("CAS") == 2, out
	assert out.count("outcome=seeded reason=claude_live_copy_hold") == 1, out
	assert "Could not create the merge lease record" not in out, out


FAKE_GIT_REMOTE_ADD_FAILS = textwrap.dedent(
	r"""
	#!/usr/bin/env bash
	case " $* " in
		*" remote add "*) echo "error: simulated remote add failure" >&2; echo "second line" >&2; exit 1 ;;
	esac
	exec "${REAL_GIT}" "$@"
	"""
).lstrip()


def test_probe_init_failure_names_its_stage(tmp_path: Path) -> None:
	real_git = shutil.which("git")
	assert real_git
	head = "c" * 40
	case = tmp_path / "remote_add"
	case.mkdir()
	git_dir = case / "fakegit"
	git_dir.mkdir()
	(git_dir / "git").write_text(FAKE_GIT_REMOTE_ADD_FAILS, encoding="utf-8")
	(git_dir / "git").chmod(0o755)
	result = _run_lib(case, HOLD_CALL.format(mode="check", head=head), server=None, head=head,
		env_extra={"PATH": f"{git_dir}:{case / 'bin'}:{os.environ['PATH']}", "REAL_GIT": real_git})
	assert "rc=2 outcome=unknown reason=probe_init_failed" in result["stdout"], result["stderr"]
	probe = [line for line in result["stderr"].splitlines() if line.startswith("CLAUDE_LIVE_COPY_PREMERGE_HOLD_PROBE ")]
	assert len(probe) == 1, result["stderr"]
	assert probe[0].startswith("CLAUDE_LIVE_COPY_PREMERGE_HOLD_PROBE pr=7 stage=remote_add rc=1 err=")
	# One line: the error's newline became a space.
	assert "error: simulated remote add failure second line" in probe[0]
	stderr_lines = result["stderr"].splitlines()
	main = [i for i, line in enumerate(stderr_lines) if "outcome=unknown reason=probe_init_failed" in line]
	assert main and main[0] < stderr_lines.index(probe[0])
	assert not list(case.glob("claude-live-copy-hold.*"))

	case = tmp_path / "mktemp"
	case.mkdir()
	result = _run_lib(case, HOLD_CALL.format(mode="check", head=head), server=None, head=head,
		env_extra={"RUNNER_TEMP": str(case / "missing" / "dir")})
	assert "rc=2 outcome=unknown reason=probe_init_failed" in result["stdout"], result["stderr"]
	assert "CLAUDE_LIVE_COPY_PREMERGE_HOLD_PROBE pr=7 stage=mktemp rc=1 err=" in result["stderr"]
	probe = next(line for line in result["stderr"].splitlines() if line.startswith("CLAUDE_LIVE_COPY_PREMERGE_HOLD_PROBE "))
	assert len(probe.split(" err=", 1)[1].encode()) <= 300


def test_review_job_git_dir_and_work_tree_do_not_break_the_probe(tmp_path: Path) -> None:
	# The review job exports GIT_DIR and GIT_WORK_TREE to every later step
	# ("Activate workspace shell context" in review_autofix.yml). `git init
	# --bare` refuses GIT_WORK_TREE, which left every judge merge at
	# probe_init_failed (lease wait, then released). The probe must ignore them.
	server, head = _origin(tmp_path, pr_live_copy=True)
	checkout = tmp_path / "workspace"
	checkout.mkdir()
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="check", head=head), server=server, head=head,
		files=f"{TEMPLATE}\n{LIVE}",
		env_extra={"GIT_DIR": str(tmp_path / "repo" / ".git"), "GIT_WORK_TREE": str(checkout)})
	assert "rc=0 outcome=clear reason=no_pr_caused_drift" in result["stdout"], result["stderr"]
	assert "probe_init_failed" not in result["stdout"] + result["stderr"]


def test_every_probe_bare_init_drops_the_review_job_git_env() -> None:
	# _pr_probe_repo_init and _mt_probe_repo_init have no end-to-end test with
	# GIT_DIR/GIT_WORK_TREE exported; keep the env -u prefix on every bare init.
	for script in (LIB, MERGE_TRAIN):
		lines = [line for line in script.read_text().splitlines() if "git init -q --bare" in line]
		assert lines, script
		for line in lines:
			assert "env -u GIT_DIR -u GIT_WORK_TREE " in line, (script.name, line.strip())


# --- issue #11344: review mirror commits hold until a person releases the head ---

MIRROR_TRAILER = f"AI-Claude-Live-Mirror: {LIVE}"


def _mirror_commit(root: Path, text: str, subject: str = "[ai-autofix] apply PR fixes", trailer: str = MIRROR_TRAILER) -> str:
	(root / TEMPLATE).write_text(text, encoding="utf-8")
	(root / LIVE).write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", subject, "-m", trailer)
	return _git(root, "rev-parse", "HEAD")


def test_review_mirror_commit_is_held_even_without_drift(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	# #10814's shape: a non-pipeline branch by a trusted author, which the
	# drift rule alone would exempt or clear.
	_branch(root, "claude/fix-hook")
	head = _mirror_commit(root, "v2\n", subject="Fix the hook")
	expected = {"outcome": "held", "reason": "review_mirror_commit", "paths": ["hooks/guard.py"], "inherited": 0, "mirror": True}
	assert _hold(root, base, head, head_ref="claude/fix-hook") == expected
	# A pipeline branch with the autofix subject is held the same way.
	_git(root, "checkout", "-q", "-b", "ai/issue-9")
	head = _mirror_commit(root, "v3\n")
	assert _hold(root, base, head) == expected
	# Without the trailer the same content is not held.
	plain = _repo(tmp_path / "plain")
	plain_base = _git(plain, "rev-parse", "HEAD")
	_branch(plain, "claude/fix-hook")
	plain_head = _mirror_commit(plain, "v2\n", subject="Fix the hook", trailer="No trailer here.")
	assert _hold(plain, plain_base, plain_head, head_ref="claude/fix-hook")["outcome"] in ("exempt", "clear")


def test_drift_hold_wins_over_the_mirror_hold(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	_mirror_commit(root, "v2\n")
	# Another template left ahead of its live copy: today's drift latch wins.
	head = _commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n"})
	result = _hold(root, base, head)
	assert (result["reason"], result["paths"]) == ("template_ahead_of_live_copy", ["hooks/other.py"])
	assert "mirror" not in result


def test_mirror_trailer_for_a_path_the_pr_no_longer_changes_is_not_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	_mirror_commit(root, "v2\n")
	head = _commit(root, {TEMPLATE: "v1\n", LIVE: "v1\n"})
	assert _hold(root, base, head)["outcome"] != "held"


def test_invalid_mirror_trailer_fails_closed(tmp_path: Path) -> None:
	for index, trailer in enumerate(("AI-Claude-Live-Mirror: .claude/../etc/passwd", "AI-Claude-Live-Mirror: hooks/guard.py", "AI-Claude-Live-Mirror: .claude/a b.py")):
		case = tmp_path / f"case{index}"
		case.mkdir()
		root = _repo(case)
		base = _git(root, "rev-parse", "HEAD")
		_branch(root, "ai/issue-9")
		head = _mirror_commit(root, "v2\n", trailer=trailer)
		result = _hold(root, base, head)
		assert (result["outcome"], result["reason"]) == ("error", "mirror_trailer_invalid"), trailer


HEAD_SHA = "c" * 40


def _review(state: str = "APPROVED", commit: str = HEAD_SHA, login: str = "alice", user_type: str = "User", association: str = "MEMBER") -> dict:
	return {"state": state, "commit_id": commit, "user": {"login": login, "type": user_type}, "author_association": association}


def _comment(body: str, login: str = "alice", user_type: str = "User", association: str = "OWNER", app: object = None) -> dict:
	return {"body": body, "user": {"login": login, "type": user_type}, "author_association": association, "performed_via_github_app": app}


def test_mirror_release_by_review_or_command_on_exact_head() -> None:
	release = sync_mod.mirror_release
	assert release(HEAD_SHA, [_review()], []) == {"released": True, "via": "review"}
	for review in (_review(commit="d" * 40), _review(state="COMMENTED"), _review(login="bot[bot]"), _review(user_type="Bot"), _review(association="NONE"), _review(association="CONTRIBUTOR")):
		assert release(HEAD_SHA, [review], [])["released"] is False, review
	for body in (f"/release-claude-live {HEAD_SHA}", f"  /release-claude-live {HEAD_SHA[:12]}  \nlooks good", f"/release-claude-live {HEAD_SHA.upper()}"):
		assert release(HEAD_SHA, [], [_comment(body)]) == {"released": True, "via": "command"}, body
	refused = (
		_comment(f"/release-claude-live {'d' * 40}"),
		_comment(f"/release-claude-live {HEAD_SHA[:11]}"),
		_comment(f"please /release-claude-live {HEAD_SHA}"),
		_comment(f"/release-claude-live {HEAD_SHA}\n<!-- ai-comment-sig:v1 kid=x sig=y -->"),
		_comment(f"/release-claude-live {HEAD_SHA}\n<!-- ai:claude-live-copy-premerge-hold:v1 pr=7 head={HEAD_SHA} -->"),
		_comment(f"/release-claude-live {HEAD_SHA}", app={"slug": "x"}),
		_comment(f"/release-claude-live {HEAD_SHA}", login="pipeline[bot]"),
		_comment(f"/release-claude-live {HEAD_SHA}", association="NONE"),
	)
	for comment in refused:
		assert release(HEAD_SHA, [], [comment])["released"] is False, comment
	with pytest.raises(ValueError):
		release("not-a-sha", [], [])


def test_mirror_release_cli_prints_json_and_rejects_malformed_input(tmp_path: Path) -> None:
	reviews = tmp_path / "reviews.json"
	comments = tmp_path / "comments.json"
	reviews.write_text(json.dumps([_review()]), encoding="utf-8")
	comments.write_text("[]", encoding="utf-8")
	cmd = [sys.executable, str(SCRIPT), "mirror-release", "--head", HEAD_SHA, "--reviews-file", str(reviews), "--comments-file", str(comments)]
	ok = subprocess.run(cmd, capture_output=True, text=True, check=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
	assert ok.returncode == 0, ok.stderr
	assert json.loads(ok.stdout) == {"released": True, "via": "review"}
	comments.write_text("{", encoding="utf-8")
	bad = subprocess.run(cmd, capture_output=True, text=True, check=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
	assert bad.returncode == 2


def _mirror_origin(tmp_path: Path) -> tuple[Path, str]:
	root = _repo(tmp_path)
	_branch(root, "ai/issue-9")
	head = _mirror_commit(root, "v2\n")
	server = tmp_path / "server"
	(server / "o").mkdir(parents=True)
	_git(tmp_path, "clone", "-q", "--bare", str(root), str(server / "o" / "r.git"))
	_git(server / "o" / "r.git", "update-ref", "refs/pull/7/head", head)
	return server, head


def test_mirror_hold_apply_posts_the_release_latch(tmp_path: Path) -> None:
	server, head = _mirror_origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="apply", head=head), server=server, head=head)
	assert "rc=1 outcome=held reason=review_mirror_commit paths=hooks/guard.py" in result["stdout"], result["stderr"]
	assert result["writes"] == ["disable_auto", "comment", "label ai:needs-human", "operator_step claude-live-copy-pr-7"]
	comment = result["comment"]
	assert comment.splitlines()[-2:] == [
		f"<!-- ai:claude-live-copy-mirror-hold:v1 pr=7 head={head} -->",
		f"<!-- ai:claude-live-copy-premerge-hold:v1 pr=7 head={head} -->",
	]
	assert "`.claude/hooks/guard.py` (template: `workflow-templates/.claude/hooks/guard.py`)" in comment
	# Issue #12798: the comment no longer claims every file is a byte-for-byte copy.
	assert "byte-for-byte" not in comment
	assert "approve or release this head" in comment
	assert f"/release-claude-live {head[:12]}" in comment
	assert "copy `workflow-templates" not in comment
	assert result["steps"] == [{
		"title": "Release the .claude live-copy mirror on PR #7",
		"instructions": f"Review the `.claude/` live copies the review loop mirrored on PR #7, then release this head: an approving review on head `{head[:12]}` from a maintainer, or a comment whose first line is `/release-claude-live {head[:12]}`.",
	}]
	# One reviews read and one comments read, reused by the apply path.
	assert sum(1 for call in result["calls"] if any("/pulls/7/reviews" in arg for arg in call)) == 1
	assert sum(1 for call in result["calls"] if any("/issues/7/comments?" in arg for arg in call)) == 1
	assert "mode=apply paths=1 outcome=applied reason=latch_posted mirror=true" in result["stderr"]


def test_mirror_hold_clears_only_on_a_release_for_this_head(tmp_path: Path) -> None:
	server, head = _mirror_origin(tmp_path)
	cases = (
		({"comments": [_comment(f"/release-claude-live {head[:12]}")]}, "rc=0 outcome=clear reason=mirror_released_command"),
		({"reviews": [_review(commit=head)]}, "rc=0 outcome=clear reason=mirror_released_review"),
		({"reviews": [_review(commit="d" * 40)]}, "rc=1 outcome=held reason=review_mirror_commit"),
		({"env_extra": {"FAKE_GH_FAIL_REVIEWS_READ": "1"}}, "rc=2 outcome=unknown reason=mirror_release_unavailable"),
	)
	for index, (kwargs, expected) in enumerate(cases):
		case = tmp_path / f"case{index}"
		case.mkdir()
		result = _run_lib(case, HOLD_CALL.format(mode="apply", head=head), server=server, head=head, **kwargs)
		assert expected in result["stdout"], (expected, result["stdout"], result["stderr"])
		if not expected.startswith("rc=1"):
			assert result["writes"] in ([], ["disable_auto"]) and "comment" not in result["writes"], result["writes"]


def test_mirror_hold_survives_a_later_template_restore(tmp_path: Path) -> None:
	# Inherited drift: the base template is ahead of its live copy. The PR's
	# mirror leaves the live copy at the base template text after a later
	# round restores the template, so the template diff is empty but the
	# AI-written live change remains.
	root = _repo(tmp_path)
	_commit(root, {TEMPLATE: "t0\n"})
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	_mirror_commit(root, "t1\n")
	head = _mirror_commit(root, "t0\n")
	assert _git(root, "diff", "--name-only", f"{base}...{head}", "--", "workflow-templates/.claude/") == ""
	result = _hold(root, base, head)
	assert (result["outcome"], result["reason"], result["paths"], result.get("mirror")) == ("held", "review_mirror_commit", ["hooks/guard.py"], True)


def test_live_only_file_list_reaches_the_helper(tmp_path: Path) -> None:
	server, head = _mirror_origin(tmp_path)
	result = _run_lib(tmp_path, HOLD_CALL.format(mode="check", head=head), server=server, head=head, files=LIVE)
	assert "rc=1 outcome=held reason=review_mirror_commit" in result["stdout"], (result["stdout"], result["stderr"])


def test_cached_mirror_hold_rereads_the_release_in_a_long_lived_process(tmp_path: Path) -> None:
	server, head = _mirror_origin(tmp_path)
	check = HOLD_CALL.format(mode="check", head=head)
	release = json.dumps([_review(commit=head)])
	body = (
		check
		# Within the 300-second window the cached held verdict is reused.
		+ check
		+ f"printf '%s' {release!r} > \"${{FAKE_GH_DIR}}/reviews.json\"\n"
		+ check
		# Past the window the release is read again; the git verdict stays cached.
		+ f"_CLAUDE_LIVE_COPY_HOLD_CACHE[7:{head}]=\"$(jq -c '.checked_at = \"0\"' <<< \"${{_CLAUDE_LIVE_COPY_HOLD_CACHE[7:{head}]}}\")\"\n"
		+ check
	)
	result = _run_lib(tmp_path, body, server=server, head=head)
	verdicts = [line.split(" paths=")[0] for line in result["stdout"].splitlines() if line.startswith("rc=")]
	assert verdicts == ["rc=1 outcome=held reason=review_mirror_commit"] * 3 + ["rc=0 outcome=clear reason=mirror_released_review"], result["stdout"]
	assert sum(1 for call in result["calls"] if any("/pulls/7/reviews" in arg for arg in call)) == 2
	assert sum(1 for call in result["calls"] if any(arg.endswith("/pulls/7") for arg in call)) == 1


# --- issue #12205: the review loop mirrors an implementation-commit template edit ---

COMMIT_SCRIPT = REPO_ROOT / "scripts" / "review_commit_changes.sh"
WRITE_GUARD = REPO_ROOT / "scripts" / "write_guard.sh"


def _run_review_commit_step(tmp_path: Path, root: Path, base: str) -> subprocess.CompletedProcess[str]:
	"""The real review commit step, with the helper staged beside it as the support bundle does."""
	support = tmp_path / "support"
	support.mkdir()
	for script in (COMMIT_SCRIPT, WRITE_GUARD, SCRIPT):
		shutil.copy2(script, support / script.name)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	summary = tmp_path / "editor_summary.txt"
	summary.write_text("Changes made:\n- none\n\nChange status:\n- not-edited\n", encoding="utf-8")
	last_diff = tmp_path / "last_run.diff"
	last_diff.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": os.devnull,
		"PYTHONDONTWRITEBYTECODE": "1",
		"CAN_PUSH": "true",
		"IS_WORKFLOW_SOURCE_REPO": "true",
		"ALLOW_WORKFLOW_EDITS": "true",
		"RUNTIME_DIR": str(runtime),
		"COMMITTED_FILES_FILE": str(runtime / "committed_files.txt"),
		"GITHUB_ENV": str(tmp_path / "github_env"),
		"GITHUB_OUTPUT": str(tmp_path / "github_output"),
		"LAST_RUN_DIFF_FILE": str(last_diff),
		"EDITOR_SUMMARY_FILE": str(summary),
		"GH_PAT": "dummy",
		"GITHUB_REPOSITORY": REPO,
		"PR_NUMBER": "7",
		"REVIEW_TWIN_PARITY_BASE_SHA": base,
		"TMPDIR": str(tmp_path),
		"REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "true",
		"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": REPO,
		"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": "true",
		"MERGE_LEASE_ENABLED": "true",
	}
	return subprocess.run(["bash", str(support / COMMIT_SCRIPT.name)], cwd=root, capture_output=True, text=True, env=env, timeout=120, check=False)


def test_implementer_mirror_commit_is_held(tmp_path: Path) -> None:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	reviewed = _commit(root, {TEMPLATE: "v2\n"})
	_git(root, "remote", "add", "origin", "https://example.invalid/o/r.git")
	# Before the review round: the template is ahead of its live copy.
	assert _hold(root, base, reviewed)["reason"] == "template_ahead_of_live_copy"
	result = _run_review_commit_step(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"outcome=mirrored_path path={LIVE} source=implementer" in result.stdout
	head = _git(root, "rev-parse", "HEAD")
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _git(root, "show", f"HEAD:{LIVE}") == "v2"
	assert MIRROR_TRAILER in _git(root, "log", "-1", "--format=%B").splitlines()
	# The mirror commit clears the drift, and the mirror hold keeps the merge
	# for a person (#10888 unchanged).
	expected = {"outcome": "held", "reason": "review_mirror_commit", "paths": ["hooks/guard.py"], "inherited": 0, "mirror": True}
	assert _hold(root, base, head) == expected


# --- issue #12257: the pre-merge check releases a mirror-held head (via=auto_check) ---

SECRET = "test-signing-secret"
BOT = {"login": "github-actions[bot]", "type": "Bot", "association": "NONE"}


@pytest.fixture
def auto_env(monkeypatch):
	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", SECRET)
	monkeypatch.delenv("CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED", raising=False)
	return monkeypatch


def _auto_repo(tmp_path: Path, text: str = "v2\n") -> tuple[Path, str, str]:
	root = _repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _mirror_commit(root, text)
	return root, base, head


def _auto(root: Path, base: str, pr: int = 7) -> dict:
	return {"git_dir": str(root / ".git"), "base": base, "repository": REPO, "pr": pr}


def _record(root: Path, base: str, head: str, *, pr: int = 7, verdict: str = "approve", repository: str = REPO,
		secret: str = SECRET, digest: str | None = None, record_head: str | None = None) -> dict:
	inputs = sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)
	assert inputs["ok"], inputs
	body = sync_mod.auto_check_record_body(
		secret, repository, pr, record_head or head, verdict, "approved" if verdict == "approve" else "rejected",
		inputs["paths"], digest or inputs["diff_sha256"], inputs["results"], ["ok"],
	)
	return _comment(body, login=BOT["login"], user_type=BOT["type"], association=BOT["association"])


def test_clean_record_releases_the_head_via_auto_check(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	inputs = sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)
	assert (inputs["ok"], inputs["hold"], inputs["paths"], inputs["gate_changed"]) == (True, "", ["hooks/guard.py"], False)
	record = _record(root, base, head)
	assert record["body"].startswith(f"<!-- ai:claude-live-premerge-check:v1 pr=7 head={head} verdict=approve reason=approved paths=hooks/guard.py diff_sha256=")
	assert sync_mod.mirror_release(head, [], [record], auto=_auto(root, base)) == {"released": True, "via": "auto_check"}
	# Without the auto inputs the record is never a person's release.
	assert sync_mod.mirror_release(head, [], [record])["released"] is False
	# Both person routes still work, and win first.
	assert sync_mod.mirror_release(head, [_review(commit=head)], [record], auto=_auto(root, base))["via"] == "review"
	assert sync_mod.mirror_release(head, [], [_comment(f"/release-claude-live {head[:12]}")], auto=_auto(root, base))["via"] == "command"


def test_record_problems_keep_the_hold(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	good = _record(root, base, head)
	sig = good["body"].split(" sig=", 1)[1][:64]
	forged = dict(good, body=good["body"].replace(f"sig={sig}", "sig=" + ("0" * 64), 1))
	unsigned = dict(good, body=good["body"].replace(f" sig={sig}", "", 1))
	short = dict(good, body=good["body"].replace(f"head={head}", f"head={head[:12]}", 1))
	cases = {
		"forged": forged,
		"unsigned": unsigned,
		"short_sha": short,
		"other_pr": _record(root, base, head, pr=8),
		"other_repository": _record(root, base, head, repository="o/other"),
		"wrong_secret": _record(root, base, head, secret="another-secret"),
		"changed_digest": _record(root, base, head, digest="0" * 64),
		"hold_verdict": _record(root, base, head, verdict="hold"),
		"older_head": _record(root, base, head, record_head="d" * 40),
	}
	for name, comment in cases.items():
		assert sync_mod.mirror_release(head, [], [comment], auto=_auto(root, base))["released"] is False, name
	# An approve record beside a hold record for the same head holds.
	assert sync_mod.mirror_release(head, [], [good, cases["hold_verdict"]], auto=_auto(root, base))["released"] is False


def test_record_for_an_older_head_does_not_release_a_new_push(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	old = _record(root, base, head)
	new_head = _mirror_commit(root, "v3\n")
	assert sync_mod.mirror_release(new_head, [], [old], auto=_auto(root, base))["released"] is False


def test_switch_off_or_secret_unset_keeps_the_hold(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	record = _record(root, base, head)
	auto_env.setenv("CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED", "false")
	assert sync_mod.mirror_release(head, [], [record], auto=_auto(root, base))["released"] is False
	auto_env.delenv("CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED")
	auto_env.delenv("AI_COMMENT_SIGNING_SECRET")
	assert sync_mod.mirror_release(head, [], [record], auto=_auto(root, base))["released"] is False


def _signed_anyway(root: Path, base: str, head: str) -> dict:
	"""An approve record signed over whatever the inputs computed (a hold included)."""
	inputs = sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)
	body = sync_mod.auto_check_record_body(SECRET, REPO, 7, head, "approve", "approved", inputs["paths"], inputs["diff_sha256"], inputs["results"])
	return _comment(body, login=BOT["login"], user_type=BOT["type"], association=BOT["association"])


def test_extra_live_path_gate_change_or_tripwire_keeps_the_hold(tmp_path: Path, auto_env) -> None:
	# An extra `.claude/` change beside the mirror.
	root, base, head = _auto_repo(tmp_path / "extra")
	head = _commit(root, {".claude/hooks/other.py": "o2\n"})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] == "extra_live_path"
	assert sync_mod.mirror_release(head, [], [_signed_anyway(root, base, head)], auto=_auto(root, base))["released"] is False
	# A template-only change beside the mirror is not in the reviewed diff.
	root, base, head = _auto_repo(tmp_path / "template")
	head = _commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n"})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] == "extra_template_path"
	assert sync_mod.mirror_release(head, [], [_signed_anyway(root, base, head)], auto=_auto(root, base))["released"] is False
	# An unmirrored template renamed out of the template tree (rename detection
	# would hide its source path).
	root, base, head = _auto_repo(tmp_path / "rename")
	(root / "docs").mkdir()
	_git(root, "mv", "workflow-templates/.claude/hooks/other.py", "docs/other.py")
	head = _commit(root, {})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] == "extra_template_path"
	assert sync_mod.mirror_release(head, [], [_signed_anyway(root, base, head)], auto=_auto(root, base))["released"] is False
	# A change to a file the check itself runs.
	root, base, head = _auto_repo(tmp_path / "gate")
	(root / "scripts").mkdir()
	head = _commit(root, {"scripts/pr_checks_lib.sh": "# changed\n"})
	inputs = sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)
	assert (inputs["gate_changed"], inputs["hold"]) == (True, "gate_changed_in_push")
	assert sync_mod.mirror_release(head, [], [_signed_anyway(root, base, head)], auto=_auto(root, base))["released"] is False
	# A tripwire hit (a new process import in a hook).
	root, base, head = _auto_repo(tmp_path / "trip", "v1\nimport subprocess\n")
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] in ("process", "new_import")
	assert sync_mod.mirror_release(head, [], [_signed_anyway(root, base, head)], auto=_auto(root, base))["released"] is False


def test_live_copy_that_differs_from_its_template_on_the_head_is_held(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	head = _commit(root, {LIVE: "v3\n"})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] == "live_template_mismatch"


def _auto_cli(command: str, root: Path, base: str, head: str, review_dir: Path, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
	args = [sys.executable, str(SCRIPT), command, "--git-dir", str(root / ".git"), "--base", base, "--head", head,
		"--repository", REPO, "--pr", "7", "--review-dir", str(review_dir), *extra]
	run_env = {**_git_env(), "PYTHONDONTWRITEBYTECODE": "1", "AI_COMMENT_SIGNING_SECRET": SECRET, **(env or {})}
	run_env.pop("CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED", None)
	return subprocess.run(args, capture_output=True, text=True, check=False, env=run_env, timeout=120)


def _reviewed(tmp_path: Path, reply: str | None, engine_rc: int = 0, text: str = "v2\n") -> tuple[Path, str, str, dict, str]:
	root, base, head = _auto_repo(tmp_path, text)
	review_dir = tmp_path / "review"
	check = _auto_cli("premerge-auto-check", root, base, head, review_dir)
	assert check.returncode == 0, check.stderr
	checked = json.loads(check.stdout)
	if checked["outcome"] == "review_pending":
		helper = sync_mod._auto_approve_module()
		assert list(helper.load_bundle(review_dir / "bundle")) == ["hooks/guard.py"]
		if reply is not None:
			(review_dir / "reply.txt").write_text(reply, encoding="utf-8")
		(review_dir / "review_result.json").write_text(json.dumps({"engine_rc": engine_rc}), encoding="utf-8")
	body_file = tmp_path / "record.md"
	record = _auto_cli("premerge-auto-record", root, base, head, review_dir, "--body-file", str(body_file))
	assert record.returncode == 0, record.stderr
	return root, base, head, json.loads(record.stdout), body_file.read_text(encoding="utf-8")


def test_cli_approve_reply_records_a_releasing_comment(tmp_path: Path, auto_env) -> None:
	root, base, head, result, body = _reviewed(tmp_path, '{"verdict": "approve", "reasons": ["behaviour preserving"]}')
	assert (result["verdict"], result["reason"]) == ("approve", "approved")
	for token in ("/approved", "/answer", "/reclarify"):
		assert token not in body
	comment = _comment(body, login=BOT["login"], user_type=BOT["type"], association=BOT["association"])
	assert sync_mod.mirror_release(head, [], [comment], auto=_auto(root, base)) == {"released": True, "via": "auto_check"}
	found = tmp_path / "comments.json"
	found.write_text(json.dumps([comment]), encoding="utf-8")
	lookup = subprocess.run(
		[sys.executable, str(SCRIPT), "premerge-auto-find", "--head", head, "--repository", REPO, "--pr", "7", "--comments-file", str(found)],
		capture_output=True, text=True, check=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "AI_COMMENT_SIGNING_SECRET": SECRET},
	)
	assert json.loads(lookup.stdout) == {"outcome": "found", "verdicts": ["approve"]}


@pytest.mark.parametrize(
	("reply", "engine_rc", "reason"),
	[
		('{"verdict": "hold", "reasons": ["adds a network call"]}', 0, "rejected"),
		("Sure, approve.", 0, "malformed"),
		('{"verdict": "approve", "reasons": ["ok"]} trailing', 0, "malformed"),
		(None, 0, "reply_missing"),
		('{"verdict": "approve", "reasons": ["ok"]}', 124, "review_timeout"),
		('{"verdict": "approve", "reasons": ["ok"]}', 1, "review_error"),
	],
)
def test_cli_non_approve_reviews_record_a_hold(tmp_path: Path, auto_env, reply, engine_rc: int, reason: str) -> None:
	root, base, head, result, body = _reviewed(tmp_path, reply, engine_rc)
	assert (result["verdict"], result["reason"]) == ("hold", reason)
	comment = _comment(body, login=BOT["login"], user_type=BOT["type"], association=BOT["association"])
	assert sync_mod.mirror_release(head, [], [comment], auto=_auto(root, base))["released"] is False


def test_cli_tripwire_hit_records_a_hold_without_a_review(tmp_path: Path, auto_env) -> None:
	_root, _base, _head, result, body = _reviewed(tmp_path, None, text="v1\nimport socket\n")
	assert result["verdict"] == "hold" and result["reason"] in ("network", "new_import")
	assert "tripwire=" in body and "Held:" in body


def test_shell_hold_clears_on_a_signed_approve_record(tmp_path: Path) -> None:
	server, head = _mirror_origin(tmp_path)
	root = tmp_path / "repo"
	base = _git(root, "rev-parse", "main")
	inputs = sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)
	body = sync_mod.auto_check_record_body(SECRET, REPO, 7, head, "approve", "approved", inputs["paths"], inputs["diff_sha256"], inputs["results"])
	record = _comment(body, login=BOT["login"], user_type=BOT["type"], association=BOT["association"])
	cases = (
		({"AI_COMMENT_SIGNING_SECRET": SECRET}, [record], "rc=0 outcome=clear reason=mirror_released_auto_check"),
		({}, [record], "rc=1 outcome=held reason=review_mirror_commit"),
		({"AI_COMMENT_SIGNING_SECRET": SECRET, "CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED": "false"}, [record], "rc=1 outcome=held reason=review_mirror_commit"),
		({"AI_COMMENT_SIGNING_SECRET": SECRET, "FAKE_GH_FAIL_COMMENTS_READ": "1"}, [record], "rc=2 outcome=unknown reason=mirror_release_unavailable"),
	)
	for index, (env_extra, comments, expected) in enumerate(cases):
		case = tmp_path / f"case{index}"
		case.mkdir()
		result = _run_lib(case, HOLD_CALL.format(mode="check", head=head), server=server, head=head, comments=comments,
			env_extra={"AI_COMMENT_SIGNING_SECRET": "", **env_extra}, auto_helpers=True)
		assert expected in result["stdout"], (expected, result["stdout"], result["stderr"])
		assert not list(case.glob("claude-live-copy-auto.*")), "the auto-check fetch dir must be removed"


# --- Issue #12798: follow-class drift reports `pending_sync` instead of holding ---

FOLLOW_DOC = "docs/guide.md"


def _follow_repo(tmp_path: Path) -> Path:
	root = tmp_path / "repo"
	for base in ("workflow-templates/.claude", ".claude"):
		(root / base / "docs").mkdir(parents=True)
		(root / base / "docs" / "guide.md").write_text("g1\n", encoding="utf-8")
	for base in ("workflow-templates/.claude", ".claude"):
		(root / base / "hooks").mkdir(parents=True)
		(root / base / "hooks" / "guard.py").write_text("v1\n", encoding="utf-8")
	(root / ".github" / "ai").mkdir(parents=True)
	(root / ".github" / "ai" / "claude_template_divergence.json").write_text(json.dumps({"divergent": {}}), encoding="utf-8")
	_git(tmp_path, "init", "-q", "-b", "main", str(root))
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	return root


@pytest.fixture
def follow_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
	monkeypatch.setenv("CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY", REPO)
	monkeypatch.delenv("CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED", raising=False)
	monkeypatch.delenv("CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED", raising=False)
	return monkeypatch


def test_follow_drift_is_clear_with_pending_sync(tmp_path: Path, follow_env) -> None:
	root = _follow_repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {f"workflow-templates/.claude/{FOLLOW_DOC}": "g2\n"})
	assert _hold(root, base, head) == {
		"outcome": "clear", "reason": "follow_after_merge", "paths": [], "inherited": 0, "pending_sync": [FOLLOW_DOC],
	}


def test_hook_drift_still_holds_with_follow_active(tmp_path: Path, follow_env) -> None:
	root = _follow_repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n"})
	assert _hold(root, base, head) == {
		"outcome": "held", "reason": "template_ahead_of_live_copy", "paths": ["hooks/guard.py"], "inherited": 0, "pending_sync": [],
	}


def test_mixed_drift_holds_and_names_only_guarded_path(tmp_path: Path, follow_env) -> None:
	root = _follow_repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {TEMPLATE: "v2\n", f"workflow-templates/.claude/{FOLLOW_DOC}": "g2\n"})
	result = _hold(root, base, head)
	assert (result["outcome"], result["reason"], result["paths"], result["pending_sync"]) == (
		"held", "template_ahead_of_live_copy", ["hooks/guard.py"], [FOLLOW_DOC],
	)


def test_follow_switch_off_keeps_todays_hold(tmp_path: Path, follow_env) -> None:
	follow_env.setenv("CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED", "false")
	root = _follow_repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	head = _commit(root, {f"workflow-templates/.claude/{FOLLOW_DOC}": "g2\n"})
	assert _hold(root, base, head) == {"outcome": "held", "reason": "template_ahead_of_live_copy", "paths": [FOLLOW_DOC], "inherited": 0}


def test_existing_mirror_trailer_still_holds_with_follow_active(tmp_path: Path, follow_env) -> None:
	root = _follow_repo(tmp_path)
	base = _git(root, "rev-parse", "HEAD")
	_branch(root, "ai/issue-9")
	(root / f"workflow-templates/.claude/{FOLLOW_DOC}").write_text("g2\n", encoding="utf-8")
	(root / f".claude/{FOLLOW_DOC}").write_text("g2\n", encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "[ai-autofix] apply PR fixes", "-m", f"AI-Claude-Live-Mirror: .claude/{FOLLOW_DOC}")
	head = _git(root, "rev-parse", "HEAD")
	result = _hold(root, base, head)
	assert result["outcome"] == "held"
	assert result["reason"] == "review_mirror_commit"


def test_auto_check_exempts_a_follow_template_only_when_active(tmp_path: Path, auto_env) -> None:
	root, base, head = _auto_repo(tmp_path)
	(root / "workflow-templates/.claude/docs").mkdir(parents=True)
	head = _commit(root, {"workflow-templates/.claude/docs/new.md": "n1\n"})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head)["hold"] == "extra_template_path"
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head, follow_exempt=True)["hold"] == ""
	# A hook template beside it is still not exempt.
	head = _commit(root, {"workflow-templates/.claude/hooks/other.py": "o2\n"})
	assert sync_mod.premerge_auto_inputs(str(root / ".git"), base, head, follow_exempt=True)["hold"] == "extra_template_path"


def test_live_path_class_checks_hooks_and_settings_first() -> None:
	divergent = {"commands/deploy-activate.md", "settings.json", "hooks/guard.py"}
	assert sync_mod.live_path_class("commands/implement-plan-ai.md", divergent) == "follow"
	assert sync_mod.live_path_class("docs/new/guide.md", divergent) == "follow"
	assert sync_mod.live_path_class("commands/deploy-activate.md", divergent) == "divergent"
	assert sync_mod.live_path_class("hooks/guard.py", divergent) == "guarded"
	assert sync_mod.live_path_class("settings.json", divergent) == "guarded"
	assert sync_mod.live_path_class("scripts/safe_fetch_url.py", divergent) == "guarded"
	assert sync_mod.live_path_class("commands/tool.py", divergent) == "guarded"
