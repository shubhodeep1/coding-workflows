"""Forward-merge PRs whose `stable` side is already on `main` are closed (#11526).

#11393 (`auto/forward-merge-stable-49800001224-1`) stayed open with red final
CI for 3 days after #11381 put all of `stable` into `main`. Its head still
differed from `main` by its own `[ai-merge-resolve]` and `[ai-autofix]`
commits, so merging it would have rolled 6 files on `main` back. The fallback
step's supersede only ran when a new fallback PR opened and kept every PR with
resolution commits; a run that found `stable` already in `main` (`ahead=0`)
skipped the fallback step altogether.

These tests run scripts/forward_merge_main_sweep.sh against a local origin with
a `gh` stub that applies the script's own --jq filter through jq, and check
where the two sweep steps sit in the workflow.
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

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "forward_merge_main_sweep.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "forward-merge-stable-to-main.yml"
PRE_STEP = "Close forward-merge PRs already contained in main"
POST_STEP = "Close forward-merge PRs already contained in main (after fallback)"
VERIFY_STEP = "Verify forward-merge landed on main"
FALLBACK_STEP = "Fallback — open PR for manual merge"
DISPATCH_STEP = "Dispatch AI review for the fallback PR"
OLD_REF = "auto/forward-merge-stable-49800001224-1"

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
if args[:2] == ["pr", "close"]:
	if os.environ.get("GH_STUB_CLOSE_FAIL") == "1":
		sys.stderr.write("HTTP 502\x07 bad gateway\nsecond line\n")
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


def _commit(work: Path, name: str, text: str, message: str) -> None:
	(work / name).write_text(text, encoding="utf-8")
	_git(work, "add", name)
	_git(work, "commit", "-qm", message)


class Repo:
	"""A work repo that pushes to a bare origin, plus a full clone to sweep in."""

	def __init__(self, tmp: Path) -> None:
		self.tmp = tmp
		self.origin = tmp / "origin.git"
		subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], env=_env(), check=True)
		self.work = tmp / "work"
		self.work.mkdir()
		_git(self.work, "init", "-q", "-b", "main")
		_commit(self.work, "base", "base\n", "base")
		_git(self.work, "branch", "stable")

	def checkout(self, *branches: str) -> Path:
		_git(self.work, "push", "-q", "-f", str(self.origin), "main", "stable", *branches)
		clone = self.tmp / "checkout"
		subprocess.run(["git", "clone", "-q", "-b", "main", str(self.origin), str(clone)], env=_env(), check=True)
		_git(clone, "fetch", "-q", "origin", "+refs/heads/stable:refs/remotes/origin/stable", "+refs/heads/main:refs/remotes/origin/main")
		return clone


def _resolved_pr_branch(repo: Repo, ref: str = OLD_REF) -> None:
	"""The #11393 shape: cut from the old stable, main merged in by the
	resolver (its second parent is a main commit), then an autofix commit."""
	work = repo.work
	_git(work, "checkout", "-q", "stable")
	_commit(work, "stable_fix", "fix 1\n", "stable fix 1")
	_git(work, "checkout", "-q", "main")
	_commit(work, "runner_scaler", "main v1\n", "main: runner scaler change")
	_git(work, "checkout", "-q", "-b", ref, "stable")
	_git(work, "merge", "-q", "--no-ff", "-m", "[ai-merge-resolve] merge main into forward-merge", "main")
	_commit(work, "runner_scaler", "autofix version\n", "[ai-autofix] adjust runner scaler")
	_git(work, "checkout", "-q", "main")


def _main_merges_stable(repo: Repo, subject: str = "chore: forward-merge stable into main (#11381)") -> None:
	_git(repo.work, "checkout", "-q", "main")
	_git(repo.work, "merge", "-q", "--no-ff", "-m", subject, "stable")


def _run(checkout: Path, tmp: Path, mode: str, *, pulls: list[dict] | None = None, api_fail: bool = False, close_fail: bool = False, extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], list[list[str]], dict[str, str]]:
	bin_dir = tmp / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(GH_STUB, encoding="utf-8")
	gh.chmod(0o755)
	call_log = tmp / "gh_calls.jsonl"
	call_log.write_text("", encoding="utf-8")
	output = tmp / "github_output"
	output.write_text("", encoding="utf-8")
	runner_temp = tmp / "runner_temp"
	runner_temp.mkdir(exist_ok=True)
	env = _env()
	env.update(
		{
			"PATH": f"{bin_dir}:{env.get('PATH', '')}",
			"GH_CALL_LOG": str(call_log),
			"GH_STUB_PULLS": json.dumps(pulls or []),
			"GH_STUB_API_FAIL": "1" if api_fail else "0",
			"GH_STUB_CLOSE_FAIL": "1" if close_fail else "0",
			"GITHUB_OUTPUT": str(output),
			"GITHUB_REPOSITORY": "o/r",
			"RUNNER_TEMP": str(runner_temp),
		}
	)
	env.update(extra or {})
	proc = subprocess.run(["bash", str(SCRIPT), mode], cwd=checkout, env=env, text=True, capture_output=True, timeout=120, check=False)
	calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
	outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
	return proc, calls, outputs


def _open_pr(number: int, ref: str, repo: str = "o/r") -> dict:
	return {"number": number, "head": {"ref": ref, "repo": {"full_name": repo}}}


def _close_calls(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] == ["pr", "close"]]


def _api_calls(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:1] == ["api"]]


def test_resolved_and_autofixed_pr_whose_stable_side_is_on_main_is_closed() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		_commit(repo.work, "later", "later\n", "later main work (#11400)")
		checkout = repo.checkout(OLD_REF)
		carrier = _git(checkout, "rev-parse", "origin/main~1")
		proc, calls, outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF), _open_pr(7, "claude/unrelated")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=superseded_by_main old_pr=11393 " in proc.stdout
		assert f"carrier={carrier[:12]} carrier_pr=11381 pass=pre" in proc.stdout
		closes = _close_calls(calls)
		assert len(closes) == 1 and closes[0][:3] == ["pr", "close", "11393"]
		comment = closes[0][closes[0].index("--comment") + 1]
		assert f"through #11381 (commit `{carrier[:12]}`)" in comment
		assert "--delete-branch" not in closes[0]
		assert len(_api_calls(calls)) == 1
		assert outputs.get("closed_prs") == "11393"
		cache = Path(outputs["open_prs_file"])
		assert cache.read_text(encoding="utf-8") == ""
		assert "outcome=main_sweep_done pass=pre checked=1 closed=1 kept=0" in proc.stdout


def test_pr_whose_stable_side_is_not_on_main_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		checkout = repo.checkout(OLD_REF)
		proc, calls, outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=main_sweep_kept old_pr=11393 reason=stable_side_not_in_main pass=pre" in proc.stdout
		assert _close_calls(calls) == []
		assert Path(outputs["open_prs_file"]).read_text(encoding="utf-8") == f"11393 {OLD_REF}\n"


def test_newer_stable_merged_into_the_branch_keeps_it_even_if_first_merge_parent_is_on_main() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		work = repo.work
		_git(work, "checkout", "-q", "stable")
		_commit(work, "stable_fix", "fix 1\n", "stable fix 1")
		_main_merges_stable(repo, "chore: forward-merge stable into main (#100)")
		_git(work, "checkout", "-q", "-b", OLD_REF, "stable")
		# First merge's second parent is a main commit (already on main).
		_git(work, "merge", "-q", "--no-ff", "-m", "[ai-merge-resolve] merge main", "main")
		_git(work, "checkout", "-q", "stable")
		_commit(work, "stable_fix2", "fix 2\n", "stable fix 2")
		_git(work, "checkout", "-q", OLD_REF)
		_git(work, "merge", "-q", "--no-ff", "-m", "merge newer stable", "stable")
		_git(work, "checkout", "-q", "main")
		checkout = repo.checkout(OLD_REF)
		proc, calls, _outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(8169, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "old_pr=8169 reason=stable_side_not_in_main" in proc.stdout
		assert _close_calls(calls) == []


def test_listing_failure_closes_nothing_and_writes_no_cache() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF)
		proc, calls, outputs = _run(checkout, tmp, "pre", api_fail=True)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "FORWARD_MERGE_FALLBACK outcome=main_sweep_skipped pass=pre reason=list_failed" in proc.stdout
		assert _close_calls(calls) == []
		assert "open_prs_file" not in outputs


def test_unreadable_pr_head_is_kept() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_git(repo.work, "checkout", "-q", "stable")
		_commit(repo.work, "stable_fix", "fix 1\n", "stable fix 1")
		_main_merges_stable(repo)
		checkout = repo.checkout()
		proc, calls, outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(8171, "auto/forward-merge-stable-missing-1")])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=main_sweep_kept old_pr=8171 reason=read_failed pass=pre" in proc.stdout
		assert _close_calls(calls) == []
		assert "8171 auto/forward-merge-stable-missing-1" in Path(outputs["open_prs_file"]).read_text(encoding="utf-8")


def test_main_fetch_failure_closes_nothing() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF)
		_git(checkout, "remote", "set-url", "origin", str(tmp / "missing.git"))
		proc, calls, outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=main_sweep_skipped pass=pre reason=main_fetch_failed" in proc.stdout
		assert calls == []
		assert "open_prs_file" not in outputs


def test_close_failure_keeps_the_pr() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF)
		proc, calls, outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)], close_fail=True)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "::warning::Could not close forward-merge PR #11393 whose stable side is on main; leaving it open (HTTP 502 bad gateway)." in proc.stdout
		assert "outcome=main_sweep_kept old_pr=11393 reason=close_failed pass=pre" in proc.stdout
		assert "superseded_by_main" not in proc.stdout
		assert len(_close_calls(calls)) == 1
		assert outputs.get("closed_prs") == ""


def test_ahead_zero_path_closes_with_one_listing_call() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF)
		# ahead=0: stable is fully contained in main.
		assert _git(checkout, "rev-list", "--count", "origin/main..origin/stable") == "0"
		proc, calls, _outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=superseded_by_main old_pr=11393" in proc.stdout
		api_calls = _api_calls(calls)
		assert len(api_calls) == 1
		assert api_calls[0][1] == "repos/o/r/pulls?state=open&base=main&per_page=100"
		assert "--paginate" in api_calls[0]


def test_workflow_runs_the_sweep_on_every_path() -> None:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	steps = workflow["jobs"]["forward-merge"]["steps"]
	names = [step.get("name") for step in steps]
	pre = steps[names.index(PRE_STEP)]
	post = steps[names.index(POST_STEP)]
	assert names.index(VERIFY_STEP) < names.index(PRE_STEP) < names.index(FALLBACK_STEP)
	assert names.index(DISPATCH_STEP) < names.index(POST_STEP) < names.index("Summary")
	assert pre.get("id") == "main_sweep"
	assert "ahead" not in pre["if"]
	assert pre["if"] == "steps.check.outcome == 'success'"
	assert pre.get("continue-on-error") is True and post.get("continue-on-error") is True
	assert "ahead" not in post["if"] and "steps.fallback.outcome" in post["if"]
	assert "bash scripts/forward_merge_main_sweep.sh pre" in pre["run"]
	assert "bash scripts/forward_merge_main_sweep.sh post" in post["run"]
	for step in (pre, post):
		assert "${{" not in step["run"]
	assert "FORWARD_MERGE_THIS_RUN_PR" in post["env"]
	fallback = steps[names.index(FALLBACK_STEP)]
	assert fallback["env"]["FORWARD_MERGE_OPEN_PRS_FILE"] == "${{ steps.main_sweep.outputs.open_prs_file }}"


def test_post_pass_reads_the_cache_and_skips_this_runs_pr() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_git(repo.work, "branch", "auto/forward-merge-stable-200-1", "stable")
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF, "auto/forward-merge-stable-200-1")
		cache = tmp / "runner_temp" / "forward-merge-open-prs.txt"
		cache.parent.mkdir()
		cache.write_text(f"11393 {OLD_REF}\n9001 auto/forward-merge-stable-200-1\nbogus line\n", encoding="utf-8")
		proc, calls, outputs = _run(
			checkout,
			tmp,
			"post",
			extra={"FORWARD_MERGE_OPEN_PRS_FILE": str(cache), "FORWARD_MERGE_THIS_RUN_PR": "9001"},
		)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert _api_calls(calls) == []
		assert "outcome=main_sweep_kept old_pr=9001 reason=this_run_pr pass=post" in proc.stdout
		assert "outcome=superseded_by_main old_pr=11393 " in proc.stdout
		assert [call[2] for call in _close_calls(calls)] == ["11393"]
		assert "dropped 1 invalid forward-merge PR line(s)" in proc.stderr
		assert outputs.get("closed_prs") == "11393"
		assert "open_prs_file" not in outputs


def test_post_pass_without_cache_is_skipped() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		checkout = repo.checkout()
		proc, calls, _outputs = _run(checkout, tmp, "post", extra={"FORWARD_MERGE_OPEN_PRS_FILE": str(tmp / "absent.txt")})
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=main_sweep_skipped pass=post reason=cache_missing" in proc.stdout
		assert calls == []


def test_hostile_listing_entries_are_ignored_and_no_pr_number_gives_none() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo, "chore: forward-merge stable into main")
		checkout = repo.checkout(OLD_REF)
		pulls = [
			_open_pr(11393, OLD_REF),
			_open_pr(8000, OLD_REF, repo="fork/r"),
			_open_pr(8001, "auto/forward-merge-stable-$(touch pwned)"),
			_open_pr(8002, "auto/forward-merge-stable-a..b"),
		]
		proc, calls, _outputs = _run(checkout, tmp, "pre", pulls=pulls)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert not (checkout / "pwned").exists()
		assert [call[2] for call in _close_calls(calls)] == ["11393"]
		assert "carrier_pr=none" in proc.stdout
		comment = _close_calls(calls)[0][4]
		assert "#" not in comment
		assert "dropped 2 invalid forward-merge PR line(s)" in proc.stderr
		assert "checked=1 closed=1 kept=0" in proc.stdout


def test_missing_repository_skips() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		checkout = repo.checkout()
		proc, calls, _outputs = _run(checkout, tmp, "pre", extra={"GITHUB_REPOSITORY": ""})
		assert proc.returncode == 0
		assert "outcome=main_sweep_skipped pass=pre reason=no_repository" in proc.stdout
		assert calls == []


def test_carrier_beyond_the_scan_window_is_reported_as_none() -> None:
	# The stable side reached main more than FMMS_CARRIER_SCAN_MAX (300)
	# first-parent commits ago: the 300th scanned commit is not the carrier.
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		subprocess.run(
			["bash", "-c", 'for i in $(seq 1 301); do git commit -q --allow-empty -m "later work $i (#$((20000 + i)))"; done'],
			cwd=repo.work,
			env=_env(),
			check=True,
		)
		checkout = repo.checkout(OLD_REF)
		proc, calls, _outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=superseded_by_main old_pr=11393 " in proc.stdout
		assert "carrier=none carrier_pr=none pass=pre" in proc.stdout
		comment = _close_calls(calls)[0][4]
		assert "is already on `main`. Merging" in comment
		assert "#" not in comment


def test_carrier_at_the_last_position_of_the_scan_window_is_named() -> None:
	# The carrier is exactly the FMMS_CARRIER_SCAN_MAX-th (300th) first-parent
	# commit: the one extra commit read confirms it, so it is still named.
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		subprocess.run(
			["bash", "-c", 'for i in $(seq 1 299); do git commit -q --allow-empty -m "later work $i"; done'],
			cwd=repo.work,
			env=_env(),
			check=True,
		)
		checkout = repo.checkout(OLD_REF)
		carrier = _git(checkout, "rev-parse", "origin/main~299")
		proc, calls, _outputs = _run(checkout, tmp, "pre", pulls=[_open_pr(11393, OLD_REF)])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert f"carrier={carrier[:12]} carrier_pr=11381 pass=pre" in proc.stdout
		comment = _close_calls(calls)[0][4]
		assert f"through #11381 (commit `{carrier[:12]}`)" in comment


def test_post_pass_cache_outside_runner_temp_is_not_trusted() -> None:
	# The post pass applies the fallback step's trust check to the cache path.
	with tempfile.TemporaryDirectory(prefix="fwd_main_sweep_") as td:
		tmp = Path(td)
		repo = Repo(tmp)
		_resolved_pr_branch(repo)
		_main_merges_stable(repo)
		checkout = repo.checkout(OLD_REF)
		cache = tmp / "elsewhere.txt"
		cache.write_text(f"11393 {OLD_REF}\n", encoding="utf-8")
		proc, calls, _outputs = _run(checkout, tmp, "post", extra={"FORWARD_MERGE_OPEN_PRS_FILE": str(cache)})
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "outcome=main_sweep_skipped pass=post reason=cache_missing" in proc.stdout
		assert calls == []
