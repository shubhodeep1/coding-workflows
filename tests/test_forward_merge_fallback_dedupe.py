"""forward-merge-stable-to-main.yml must not open a second PR for one stable tip.

A release pushes to `stable`, which starts the workflow, and
test-and-mark-stable.yml's sync-to-main job dispatches it again for the same
commit. Both runs opened a fallback PR (#8169 and #8170). Each resolved the
same conflict separately; after #8169 merged, #8170 had two merge bases with
main, stayed conflicted on GitHub and never merged.

These tests run the real "Fallback — open PR for manual merge" step body
against a local origin, with a `gh` stub that applies the step's own --jq
filter through jq.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

# The gh stub evaluates the step's --jq filter with system jq.
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "forward-merge-stable-to-main.yml"
STEP_NAME = "Fallback — open PR for manual merge"

# The message the "Attempt direct merge into main" step (id: direct) commits
# (issue #12104). "{source}" is filled with the merged stable SHA.
PIPELINE_MERGE_MSG = (
	"chore: forward-merge stable into main\n\n"
	"Auto-merged by forward-merge-stable-to-main.yml so that\n"
	"bug fixes on the stable branch are also present on main.\n"
	"Source SHA: {source}\n"
	"Triggered at: deadbeef"
)

GH_STUB = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["GH_CALL_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps(args) + "\n")
if args[:1] == ["api"]:
	if os.environ.get("GH_STUB_API_FAIL") == "1":
		sys.stderr.write("HTTP 502\n")
		sys.exit(1)
	jq = args[args.index("--jq") + 1]
	out = subprocess.run(["jq", "-r", jq], input=os.environ["GH_STUB_PULLS"], text=True, capture_output=True, check=True)
	sys.stdout.write(out.stdout)
	sys.exit(0)
if args[:2] == ["pr", "create"]:
	if os.environ.get("GH_STUB_CREATE_MODE") == "exists":
		branch = args[args.index("--head") + 1]
		sys.stderr.write(f"a pull request for branch \"{branch}\" into branch \"main\" already exists\n")
		sys.exit(1)
	print("https://github.com/o/r/pull/9001")
	sys.exit(0)
if args[:2] == ["pr", "close"]:
	if os.environ.get("GH_STUB_CLOSE_FAIL") == "1":
		sys.stderr.write("HTTP 502\n")
		sys.exit(1)
	sys.exit(0)
sys.exit(0)
"""


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"}
	env.update(
		{
			"GIT_AUTHOR_NAME": "t",
			"GIT_AUTHOR_EMAIL": "t@example.com",
			"GIT_COMMITTER_NAME": "t",
			"GIT_COMMITTER_EMAIL": "t@example.com",
			"GIT_CONFIG_NOSYSTEM": "1",
		}
	)
	return env


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=True, text=True, capture_output=True).stdout.strip()


def _merge_tree_write_tree_supported() -> bool:
	# The supersede check (c) needs `git merge-tree --write-tree` (git 2.38+).
	with tempfile.TemporaryDirectory(prefix="fwd_merge_mt_probe_") as td:
		repo = Path(td)
		_git(repo, "init", "-q", "-b", "main")
		(repo / "f").write_text("x\n", encoding="utf-8")
		_git(repo, "add", "f")
		_git(repo, "commit", "-qm", "x")
		proc = subprocess.run(["git", "merge-tree", "--write-tree", "HEAD", "HEAD"], cwd=repo, env=_env(), text=True, capture_output=True, check=False)
		return proc.returncode == 0


needs_merge_tree = pytest.mark.skipif(not _merge_tree_write_tree_supported(), reason="git merge-tree --write-tree (git 2.38+) required")


def _step_body() -> str:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	for step in workflow["jobs"]["forward-merge"]["steps"]:
		if step.get("name") == STEP_NAME:
			assert "${{" not in step["run"], "the fallback body must read inputs from env:, not template expressions"
			return step["run"]
	raise AssertionError(f"step {STEP_NAME!r} not found")


def _setup(
	tmp: Path,
	*,
	existing_has_tip: bool,
	resolved_branch: bool = False,
	merge_branch: bool = False,
	merge_message: str | None = None,
	merge_tree_edit: bool = False,
	merge_extra_commit: bool = False,
) -> Path:
	origin = tmp / "origin.git"
	subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env=_env(), check=True)
	work = tmp / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	(work / "f").write_text("base\n", encoding="utf-8")
	_git(work, "add", "f")
	_git(work, "commit", "-qm", "base")
	_git(work, "checkout", "-qb", "stable")
	(work / "g").write_text("fix 1\n", encoding="utf-8")
	_git(work, "add", "g")
	_git(work, "commit", "-qm", "stable fix 1")
	# The earlier run's fallback branch, cut from stable at that time.
	_git(work, "branch", "auto/forward-merge-stable-100-1")
	branches = ["main", "stable", "auto/forward-merge-stable-100-1"]
	if resolved_branch:
		# An older fallback branch where someone pushed a resolution commit,
		# so its head is not an ancestor of the new stable tip.
		_git(work, "checkout", "-qb", "auto/forward-merge-stable-150-1")
		(work / "f").write_text("resolved\n", encoding="utf-8")
		_git(work, "commit", "-qam", "resolve conflict")
		_git(work, "checkout", "-q", "stable")
		branches.append("auto/forward-merge-stable-150-1")
	if merge_branch:
		# An older branch-protection fallback branch: the step's own merge of
		# main and the stable of that time, never an ancestor of a newer tip.
		# merge_message is a template: "{source}" is the stable SHA merged,
		# "{main}" is main's SHA.
		message = (merge_message or "chore: forward-merge stable into main").replace("{source}", _git(work, "rev-parse", "stable")).replace("{main}", _git(work, "rev-parse", "main"))
		_git(work, "checkout", "-q", "-B", "auto/forward-merge-stable-160-1", "main")
		if merge_tree_edit:
			# A hand resolution: the merge commit's tree differs from the
			# clean merge of its parents.
			_git(work, "merge", "-q", "--no-ff", "--no-commit", "stable")
			(work / "f").write_text("hand edit\n", encoding="utf-8")
			_git(work, "add", "f")
			_git(work, "commit", "-q", "-m", message)
		else:
			_git(work, "merge", "-q", "--no-ff", "-m", message, "stable")
		if merge_extra_commit:
			(work / "h").write_text("extra\n", encoding="utf-8")
			_git(work, "add", "h")
			_git(work, "commit", "-qm", "extra commit on top")
		_git(work, "checkout", "-q", "stable")
		branches.append("auto/forward-merge-stable-160-1")
	if not existing_has_tip:
		(work / "g").write_text("fix 2\n", encoding="utf-8")
		_git(work, "commit", "-qam", "stable fix 2")
	_git(work, "push", "-q", str(origin), *branches)
	checkout = tmp / "checkout"
	subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(checkout)], env=_env(), check=True)
	_git(checkout, "fetch", "-q", "origin", "stable", "main")
	return checkout


def _run(checkout: Path, tmp: Path, *, pulls: list[dict], api_fail: bool = False, close_fail: bool = False, create_mode: str = "", extra_env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], list[list[str]], dict[str, str]]:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(GH_STUB, encoding="utf-8")
	gh.chmod(0o755)
	call_log = tmp / "gh_calls.jsonl"
	call_log.write_text("", encoding="utf-8")
	output = tmp / "github_output"
	output.write_text("", encoding="utf-8")
	env = _env()
	env.update(
		{
			"PATH": f"{bin_dir}:{env.get('PATH', '')}",
			"GH_CALL_LOG": str(call_log),
			"GH_STUB_PULLS": json.dumps(pulls),
			"GH_STUB_API_FAIL": "1" if api_fail else "0",
			"GH_STUB_CLOSE_FAIL": "1" if close_fail else "0",
			"GH_STUB_CREATE_MODE": create_mode,
			"GITHUB_OUTPUT": str(output),
			"GITHUB_REPOSITORY": "o/r",
			"GITHUB_RUN_ID": "200",
			"GITHUB_RUN_ATTEMPT": "1",
			"GITHUB_SHA": _git(checkout, "rev-parse", "origin/stable"),
			"MERGE_STATUS": "conflict",
			"CONFLICT_FILES": "f",
		}
	)
	env.update(extra_env or {})
	proc = subprocess.run(["bash", "-e", "-c", _step_body()], cwd=checkout, env=env, text=True, capture_output=True, timeout=120, check=False)
	calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
	outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
	return proc, calls, outputs


def _open_pr(number: int, ref: str, repo: str = "o/r") -> dict:
	return {"number": number, "head": {"ref": ref, "repo": {"full_name": repo}}}


def _close_calls(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] == ["pr", "close"]]


def _remote_branches(checkout: Path) -> list[str]:
	return sorted(line.split("refs/heads/", 1)[1] for line in _git(checkout, "ls-remote", "--heads", "origin").splitlines())


def test_open_pr_carrying_the_stable_tip_is_reused() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		pulls = [_open_pr(8169, "auto/forward-merge-stable-100-1"), _open_pr(7, "claude/unrelated")]
		proc, calls, outputs = _run(checkout, tmp, pulls=pulls)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=reused pr=8169 head_ref=auto/forward-merge-stable-100-1" in proc.stdout
		assert outputs.get("reused_pr_number") == "8169"
		assert "pr_number" not in outputs and "pr_url" not in outputs
		assert not any(call[:2] == ["pr", "create"] for call in calls), calls
		assert _close_calls(calls) == [], calls
		assert "outcome=superseded" not in proc.stdout
		assert "auto/forward-merge-stable-200-1" not in _remote_branches(checkout)
		api_calls = [call for call in calls if call[:1] == ["api"]]
		assert len(api_calls) == 1
		assert api_calls[0][1] == "repos/o/r/pulls?state=open&base=main&per_page=100"
		assert "--paginate" in api_calls[0]


def test_fork_pr_with_a_matching_ref_name_is_not_reused() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		pulls = [_open_pr(8169, "auto/forward-merge-stable-100-1", repo="fork/r")]
		proc, calls, outputs = _run(checkout, tmp, pulls=pulls)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=open_new" in proc.stdout
		assert "reused_pr_number" not in outputs
		assert any(call[:2] == ["pr", "create"] for call in calls), calls
		assert outputs.get("pr_number") == "9001"
		assert _close_calls(calls) == [], calls


def test_open_pr_for_an_older_stable_tip_does_not_block_a_new_pr() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8169, "auto/forward-merge-stable-100-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=open_new" in proc.stdout
		assert any(call[:2] == ["pr", "create"] for call in calls), calls
		assert outputs.get("pr_number") == "9001"
		assert "reused_pr_number" not in outputs
		assert "auto/forward-merge-stable-200-1" in _remote_branches(checkout)
		assert [call[:3] for call in _close_calls(calls)] == [["pr", "close", "8169"]], calls



def test_listing_failure_fails_open_to_a_new_pr() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		proc, calls, outputs = _run(checkout, tmp, pulls=[], api_fail=True)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "Could not list open forward-merge PRs" in proc.stdout
		assert any(call[:2] == ["pr", "create"] for call in calls), calls
		assert outputs.get("pr_number") == "9001"


def test_no_open_fallback_pr_opens_a_new_one() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		proc, _calls, outputs = _run(checkout, tmp, pulls=[_open_pr(7, "claude/unrelated")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=open_new" in proc.stdout
		assert outputs.get("pr_number") == "9001"


def test_ancestor_open_pr_is_closed_as_superseded() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False)
		tip12 = _git(checkout, "rev-parse", "origin/stable")[:12]
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8169, "auto/forward-merge-stable-100-1"), _open_pr(7, "claude/unrelated")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		create_index = next(i for i, call in enumerate(calls) if call[:2] == ["pr", "create"])
		close_index = next(i for i, call in enumerate(calls) if call[:2] == ["pr", "close"])
		assert create_index < close_index
		assert _close_calls(calls) == [["pr", "close", "8169", "--comment", f"Superseded by #9001, which carries stable {tip12}."]]
		assert f"FORWARD_MERGE_FALLBACK outcome=superseded old_pr=8169 new_pr=9001 stable={tip12}" in proc.stdout
		assert outputs.get("pr_number") == "9001"
		assert len([call for call in calls if call[:1] == ["api"]]) == 1
		# The old branch is kept so a wrongly closed PR can be reopened.
		assert "auto/forward-merge-stable-100-1" in _remote_branches(checkout)


def test_open_pr_with_resolution_commits_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False, resolved_branch=True)
		pulls = [_open_pr(8170, "auto/forward-merge-stable-150-1"), _open_pr(8169, "auto/forward-merge-stable-100-1")]
		proc, calls, outputs = _run(checkout, tmp, pulls=pulls)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "::warning::Open forward-merge PR #8170 has commits not on stable" in proc.stdout
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8170 reason=not_ancestor" in proc.stdout
		assert [call[2] for call in _close_calls(calls)] == ["8169"], calls
		assert outputs.get("pr_number") == "9001"


def test_close_failure_fails_open() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8169, "auto/forward-merge-stable-100-1")], close_fail=True)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8169 reason=close_failed" in proc.stdout
		assert "::warning::Could not close superseded forward-merge PR #8169; leaving it open (HTTP 502)." in proc.stdout
		assert "outcome=superseded" not in proc.stdout
		assert len(_close_calls(calls)) == 1
		assert outputs.get("pr_number") == "9001"


def test_unreadable_old_head_fails_open() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8171, "auto/forward-merge-stable-missing-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8171 reason=read_failed" in proc.stdout
		assert _close_calls(calls) == [], calls
		assert outputs.get("pr_number") == "9001"


def test_older_merge_head_pr_is_kept_with_its_own_reason() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		# A merge the pipeline does not write (issue #12104 closes only its own).
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message="Merge branch 'stable' into auto/forward-merge-stable-160-1")
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8172 reason=merge_head" in proc.stdout
		assert "reason=not_ancestor" not in proc.stdout
		assert _close_calls(calls) == [], calls
		assert outputs.get("pr_number") == "9001"


def test_main_sweep_listing_is_reused_without_a_second_call() -> None:
	# Issue #11526: the main sweep step lists open forward-merge PRs once and
	# writes the ones it kept to a RUNNER_TEMP file; the fallback reuses it.
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		runner_temp = tmp / "runner_temp"
		runner_temp.mkdir()
		cache = runner_temp / "forward-merge-open-prs.txt"
		cache.write_text("8169 auto/forward-merge-stable-100-1\nnot a valid line\n", encoding="utf-8")
		proc, calls, outputs = _run(
			checkout,
			tmp,
			pulls=[],
			api_fail=True,
			extra_env={"RUNNER_TEMP": str(runner_temp), "FORWARD_MERGE_OPEN_PRS_FILE": str(cache)},
		)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=listing_reused source=main_sweep" in proc.stdout
		assert [call for call in calls if call[:1] == ["api"]] == [], calls
		assert "FORWARD_MERGE_FALLBACK outcome=reused pr=8169 head_ref=auto/forward-merge-stable-100-1" in proc.stdout
		assert outputs.get("reused_pr_number") == "8169"


def test_main_sweep_file_outside_runner_temp_is_not_trusted() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=True)
		runner_temp = tmp / "runner_temp"
		runner_temp.mkdir()
		cache = tmp / "elsewhere.txt"
		cache.write_text("8169 auto/forward-merge-stable-100-1\n", encoding="utf-8")
		proc, calls, outputs = _run(
			checkout,
			tmp,
			pulls=[_open_pr(8169, "auto/forward-merge-stable-100-1")],
			extra_env={"RUNNER_TEMP": str(runner_temp), "FORWARD_MERGE_OPEN_PRS_FILE": str(cache)},
		)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=listing_reused" not in proc.stdout
		assert len([call for call in calls if call[:1] == ["api"]]) == 1
		assert outputs.get("reused_pr_number") == "8169"


# Issue #12104: an older PR whose head is this step's own clean merge of main
# and an older stable is closed as superseded; every other merge head is kept.


@needs_merge_tree
def test_older_pipeline_merge_head_pr_is_closed_as_superseded() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message=PIPELINE_MERGE_MSG)
		tip12 = _git(checkout, "rev-parse", "origin/stable")[:12]
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		create_index = next(i for i, call in enumerate(calls) if call[:2] == ["pr", "create"])
		close_index = next(i for i, call in enumerate(calls) if call[:2] == ["pr", "close"])
		assert create_index < close_index
		assert _close_calls(calls) == [["pr", "close", "8172", "--comment", f"Superseded by #9001, which carries stable {tip12}."]]
		assert f"FORWARD_MERGE_FALLBACK outcome=superseded old_pr=8172 new_pr=9001 stable={tip12} kind=merge_head" in proc.stdout
		assert "reason=merge_head" not in proc.stdout
		assert outputs.get("pr_number") == "9001"
		assert len([call for call in calls if call[:1] == ["api"]]) == 1
		assert "auto/forward-merge-stable-160-1" in _remote_branches(checkout)


@needs_merge_tree
def test_merge_head_with_resolved_tree_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message=PIPELINE_MERGE_MSG, merge_tree_edit=True)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8172 reason=merge_head" in proc.stdout
		assert "outcome=superseded" not in proc.stdout
		assert _close_calls(calls) == [], calls
		assert outputs.get("pr_number") == "9001"


def test_merge_head_with_foreign_source_sha_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		message = PIPELINE_MERGE_MSG.replace("{source}", "{main}")
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message=message)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8172 reason=merge_head" in proc.stdout
		assert _close_calls(calls) == [], calls
		assert outputs.get("pr_number") == "9001"


def test_merge_head_with_extra_commit_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message=PIPELINE_MERGE_MSG, merge_extra_commit=True)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=supersede_skipped old_pr=8172 reason=not_ancestor" in proc.stdout
		assert "outcome=superseded" not in proc.stdout
		assert _close_calls(calls) == [], calls
		assert outputs.get("pr_number") == "9001"


def test_unknown_new_pr_number_closes_nothing() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_dedupe_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, existing_has_tip=False, merge_branch=True, merge_message=PIPELINE_MERGE_MSG)
		proc, calls, outputs = _run(checkout, tmp, pulls=[_open_pr(8172, "auto/forward-merge-stable-160-1")], create_mode="exists")
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "New forward-merge PR number unknown" in proc.stdout
		assert _close_calls(calls) == [], calls
		assert "outcome=superseded" not in proc.stdout
		assert "pr_number" not in outputs


def test_direct_step_merge_message_matches_supersede_check() -> None:
	# The supersede check recognises the direct step's own merge by this
	# subject and its "Source SHA:" line; an edit to MSG must keep both.
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	steps = workflow["jobs"]["forward-merge"]["steps"]
	direct = next(step for step in steps if step.get("id") == "direct")
	lines = direct["run"].splitlines()
	assert 'MSG="chore: forward-merge stable into main' in lines
	assert any(line.startswith("Source SHA: $(git rev-parse origin/stable)") for line in lines)
	fallback = next(step for step in steps if step.get("id") == "fallback")
	assert '[ "${own_first}" != "chore: forward-merge stable into main" ]' in fallback["run"]
	assert "^Source SHA: [0-9a-f]{40}$" in fallback["run"]
