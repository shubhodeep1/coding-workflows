#!/usr/bin/env python3
"""Tests for the delta suite on a push to main (issue #10156).

A push to `main` runs static-checks, `tests-main-delta`
(scripts/ci_main_delta.sh) and `lint`; the seven gated test jobs run only
when the delta job asks for the full suite. The full suite also runs on a
`schedule`. These tests pin:

  * `select`: the base is the head of the push or scheduled ci.yml run on
    main that finished last, when it succeeded and no red run lacks a green
    run started after it finished (`run_started_at` of a first attempt; a
    re-run counts from `created_at`); every untrusted selection writes
    `full_required=true` and exits 0 (never a pass on an unknown selection);
  * `run-tests`: pass, failure and timeout; the deadline counts the time
    the job already used (issue #10737: CI_MAIN_DELTA_JOB_STARTED_EPOCH, else
    the `Runner.Worker` ancestor's age, else the step cap alone);
  * sharding (issue #10316): a selection over the cap but within the shard
    upper bound runs as 2-8 shards (`run-shard`, round robin, every file in
    exactly one shard; a red or timed-out shard fails), above it the full
    suite still runs; issue #11601: the shard count also follows the test
    definition weight, `shard_tests` is ordered so the round robin balances
    that weight, and a weight above 8 shards runs the full suite;
  * the ci.yml wiring (job, gates, trigger, concurrency, `lint`) and the
    `lint` aggregate's behaviour for delta, scheduled and other runs.

Run directly: `python3 -m pytest tests/test_ci_main_delta.py`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.ci_budget_watch import hosted_timeout_minutes  # noqa: E402
SCRIPT = REPO_ROOT / "scripts" / "ci_main_delta.sh"
SYNC_QUICK = REPO_ROOT / "scripts" / "ci_sync_quick.sh"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
REPO = "owner/repo"
DELTA_JOB = "tests-main-delta"
SHARDS_JOB = "tests-main-delta-shards"
SHARDS_IF = "inputs.mode != 'quick' && needs.tests-main-delta.outputs.full_required == 'false' && needs.tests-main-delta.outputs.shard_count != '0' && needs.tests-main-delta.outputs.shard_count != ''"
# What `select` writes when the selection runs in tests-main-delta itself.
UNSHARDED = {"shard_count": "0", "shard_indexes": "[]", "shard_tests": "[]", "worker_tests": "false", "worker_tools": "none",
	"delta_owner_jobs": "none", "full_required": "false"}
# Issue #11094: the held select line ends with these counts.
NO_EXTRAS = " worker_tests=0 owner_jobs=0"
# Issue #11094: the gated job that runs each sharded test file in a held delta run.
OWNER_JOBS = {
	"tests/test_orchestrate_poll_process.py": "orchestrate-poll",
	"tests/test_workflow_failure_heal.py": "tests-heal-plan-and-validation",
	"tests/test_review_merge_train.py": "tests-system-python",
}
SWITCH_OFF = {"MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED": "false"}
BROKER_TEST = "tools/claude-pool-broker/test/broker.test.ts"
RELAY_TEST = "tools/alert-relay/test/relay.test.ts"
STRUCTURE_TEST = "tests/test_ci_job_split_contract.py"
GATED_JOBS = (
	"tests-hooks-and-orchestrator",
	"tests-heal-plan-and-validation",
	"tests-promote-stall-and-review",
	"tests-release-and-log-analysis",
	"orchestrate-poll",
	"tests-system-python",
	"tests-sandbox-python",
)
GATED_IF = (
	"!cancelled() && inputs.mode != 'quick' && inputs.docs_only != 'true' && inputs.sync_quick != 'true'"
	" && (((github.event_name != 'push' || ((github.ref != 'refs/heads/main' || vars.MAIN_PUSH_DELTA_CI_ENABLED == 'false') && (!startsWith(github.ref, 'refs/heads/orchestrator/project-') || vars.INTEGRATION_PUSH_DELTA_CI_ENABLED == 'false')))"
	" && (github.event_name != 'workflow_dispatch' || inputs.pr_delta != 'true'))"
	" || (needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'true'))"
)
OWNER_ARM = ("(needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
	" && contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',{job},'))")


# Issue #11659: tests-system-python also runs when orchestrate-poll owns the
# poll module, because it runs that module's fast-fail and offload subsets.
EXTRA_OWNER_ARMS = {"tests-system-python": ("orchestrate-poll",)}


def _gated_if(job_id: str) -> str:
	if job_id not in OWNER_JOBS.values():
		return GATED_IF
	extra = "".join(" || " + OWNER_ARM.format(job=other) for other in EXTRA_OWNER_ARMS.get(job_id, ()))
	return GATED_IF[:-1] + extra + " || " + OWNER_ARM.format(job=job_id) + ")"

# The delta job runs for a push to main and for a PR delta final CI (Q12 A).
PR_DELTA_DISPATCH = ("(github.event_name == 'workflow_dispatch' && inputs.pr_delta == 'true'"
	" && inputs.docs_only != 'true' && inputs.sync_quick != 'true')")
# Issue #10927: a push to an orchestrator/project-* branch runs it too.
INTEGRATION_PUSH_ARM = ("(github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')"
	" && vars.INTEGRATION_PUSH_DELTA_CI_ENABLED != 'false')")
DELTA_IF = ("inputs.mode != 'quick' && ((github.event_name == 'push' && github.ref == 'refs/heads/main' && vars.MAIN_PUSH_DELTA_CI_ENABLED != 'false')"
	f" || {INTEGRATION_PUSH_ARM}"
	" || (github.event_name == 'workflow_dispatch' && inputs.pr_number && inputs.pr_delta == 'true' && inputs.docs_only != 'true' && inputs.sync_quick != 'true'))")

# Maps a changed `src/<name>.sh` to `tests/test_<name>.py` and passes changed
# tests/ paths through; FAKE_SELECTOR_MODE / FAKE_SELECTOR_EXTRA steer it.
FAKE_SELECTOR = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
changed = args[args.index("--changed-files-file") + 1]
out = args[args.index("--out") + 1]
mode = os.environ.get("FAKE_SELECTOR_MODE", "")
if mode == "fail":
	sys.exit(3)
if mode == "badjson":
	open(out, "w").write("{not json")
	sys.exit(0)
paths = []
for line in open(changed, encoding="utf-8"):
	parts = line.rstrip("\n").split("\t")
	path = parts[-1]
	if path.startswith("src/") and path.endswith(".sh"):
		paths.append("tests/test_" + path[4:-3] + ".py")
	elif path.startswith("tests/"):
		paths.append(path)
paths += [p for p in os.environ.get("FAKE_SELECTOR_EXTRA", "").split(",") if p]
affected = [{"path": p, "reasons": ["fake"]} for p in paths]
if mode == "nonlist":
	affected = {"path": "tests/test_a.py"}
if mode == "nonobject":
	affected = ["tests/test_a.py"]
if mode == "nokey":
	open(out, "w").write(json.dumps({"changed_files": []}))
	sys.exit(0)
if mode == "null":
	affected = None
open(out, "w").write(json.dumps({"changed_files": [], "affected_tests": affected}))
'''

FAKE_GH = r'''#!/usr/bin/env python3
import os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as fh:
	fh.write(" ".join(sys.argv[1:]) + "\n")
if os.environ.get("FAKE_GH_EXIT", "0") != "0":
	sys.stderr.write(os.environ.get("FAKE_GH_STDERR", ""))
	sys.exit(int(os.environ["FAKE_GH_EXIT"]))
sys.stdout.write(open(os.environ["FAKE_GH_RESPONSE"], encoding="utf-8").read())
'''

PS_FAILING = "#!/bin/sh\nexit 1\n"
PS_RUNNER_WORKER = '''#!/bin/sh
case "$*" in
	*comm=*) echo "Runner.Worker" ;;
	*etimes=*) echo "  330" ;;
	*ppid=*) echo "1" ;;
	*) exit 1 ;;
esac
'''
PS_NO_WORKER = '''#!/bin/sh
case "$*" in
	*comm=*) echo "bash" ;;
	*ppid=*) echo "1" ;;
	*) exit 1 ;;
esac
'''

PASSING_TEST = "def test_ok():\n\tassert True\n"
FAILING_TEST = "def test_bad():\n\tassert False\n"


def _clean_env(tmp_path: Path) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "GH_", "CI_MAIN_DELTA", "MAIN_PUSH_DELTA", "RUNNER_"))}
	env.pop("BASH_ENV", None)
	env.update({
		"HOME": str(tmp_path / "home"),
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	(tmp_path / "home").mkdir(exist_ok=True)
	return env


class Repo:
	"""A scratch git repo with the script, a fake selector and a fake gh."""

	def __init__(self, tmp_path: Path):
		self.tmp = tmp_path
		self.root = tmp_path / "repo"
		self.root.mkdir()
		self.env = _clean_env(tmp_path)
		self.bin = tmp_path / "bin"
		self.bin.mkdir()
		gh = self.bin / "gh"
		gh.write_text(FAKE_GH, encoding="utf-8")
		gh.chmod(0o755)
		# A failing `ps` by default: the job-age probe (issue #10737) must not
		# read the real runner's Runner.Worker when this suite runs in CI.
		self.ps_stub(PS_FAILING)
		self.gh_log = tmp_path / "gh.log"
		self.gh_log.write_text("", encoding="utf-8")
		self.response = tmp_path / "runs.json"
		self.output = tmp_path / "github_output"
		self.tests_file = tmp_path / "delta-tests.txt"
		self.env.update({
			"PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
			"FAKE_GH_LOG": str(self.gh_log),
			"FAKE_GH_RESPONSE": str(self.response),
			"GITHUB_OUTPUT": str(self.output),
			"CI_MAIN_DELTA_TESTS_FILE": str(self.tests_file),
			"CI_MAIN_DELTA_REPOSITORY": REPO,
			"TMPDIR": str(tmp_path),
			# Issue #12259: shard legs run serially unless a test opts in
			# (_xdist_env), so the many-file shard tests stay fast and give the
			# same result whether or not this interpreter has pytest-xdist.
			"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
		})
		(self.root / "scripts").mkdir()
		shutil.copy(SCRIPT, self.root / "scripts" / "ci_main_delta.sh")
		shutil.copy(SYNC_QUICK, self.root / "scripts" / "ci_sync_quick.sh")
		hooks = self.root / "workflow-templates" / ".claude" / "hooks"
		hooks.mkdir(parents=True)
		(hooks / "prepush_affected_tests.py").write_text(FAKE_SELECTOR, encoding="utf-8")
		(self.root / ".github" / "workflows").mkdir(parents=True)
		(self.root / ".github" / "workflows" / "ci.yml").write_text(
			"jobs:\n  x:\n    steps:\n      - run: PYTHONDONTWRITEBYTECODE=1 python3 tests/test_ci_job_split_contract.py\n", encoding="utf-8")
		(self.root / "tests").mkdir()
		(self.root / "src").mkdir()
		for name in ("a", "b"):
			(self.root / "src" / f"{name}.sh").write_text("echo 0\n", encoding="utf-8")
			(self.root / "tests" / f"test_{name}.py").write_text(PASSING_TEST, encoding="utf-8")
		# A CI-structure test (CI_SYNC_QUICK_WIRING_PATHS) that ci.yml runs as a script.
		(self.root / "tests" / "test_ci_job_split_contract.py").write_text("print('structure ok')\n", encoding="utf-8")
		for sharded in ("test_orchestrate_poll_process.py", "test_workflow_failure_heal.py", "test_review_merge_train.py"):
			(self.root / "tests" / sharded).write_text(PASSING_TEST, encoding="utf-8")
		self.git("init", "-q", "-b", "main")
		self.base = self.commit("base")

	def ps_stub(self, body: str) -> None:
		ps = self.bin / "ps"
		ps.write_text(body, encoding="utf-8")
		ps.chmod(0o755)

	def git(self, *args: str) -> str:
		return subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

	def commit(self, message: str, files: dict[str, str] | None = None) -> str:
		for rel, content in (files or {}).items():
			path = self.root / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(content, encoding="utf-8")
		self.git("add", "-A")
		self.git("commit", "-q", "--allow-empty", "-m", message)
		return self.git("rev-parse", "HEAD")

	def runs(self, *runs: dict) -> None:
		self.response.write_text(json.dumps({"workflow_runs": list(runs)}), encoding="utf-8")

	def run(self, mode: str, **env: str) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
		self.output.write_text("", encoding="utf-8")
		# ci.yml's select step sets the issue #11094 capability marker.
		full = {**self.env, "CI_MAIN_DELTA_HEAD_SHA": self.git("rev-parse", "HEAD"), "CI_MAIN_DELTA_ROUTING_SUPPORTED": "true", **env}
		proc = subprocess.run(["bash", "scripts/ci_main_delta.sh", mode], cwd=self.root, env=full, capture_output=True, text=True, timeout=300)
		outputs: dict[str, str] = {}
		for line in self.output.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			outputs[key] = value
		return proc, outputs

	def listed(self) -> list[str]:
		return [line for line in self.tests_file.read_text(encoding="utf-8").splitlines() if line]


def _run(sha: str, *, event: str = "push", conclusion: str = "success", created: str = "2026-11-26T01:00:00Z", **extra) -> dict:
	run = {"head_sha": sha, "head_branch": "main", "event": event, "status": "completed", "conclusion": conclusion,
		"path": ".github/workflows/ci.yml@refs/heads/main", "created_at": created}
	run.update(extra)
	return run


@pytest.fixture()
def repo(tmp_path: Path) -> Repo:
	return Repo(tmp_path)


def _terminal(proc: subprocess.CompletedProcess[str]) -> str:
	lines = [line for line in proc.stdout.splitlines() if line.startswith("CI_MAIN_DELTA ") and "outcome=note" not in line and "outcome=start" not in line]
	assert lines, proc.stdout + proc.stderr
	return lines[-1]


# --- select -------------------------------------------------------------------


def test_green_base_selects_every_change_since_it(repo: Repo) -> None:
	# Two pushes since the green base: the second push's run replaced the
	# first one's waiting run, so its range must cover both changes.
	repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	head = repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == UNSHARDED
	assert repo.listed() == ["tests/test_a.py", "tests/test_b.py", "tests/test_ci_job_split_contract.py"]
	line = _terminal(proc)
	assert line == f"CI_MAIN_DELTA mode=select outcome=ok reason=selected base={repo.base[:12]} head={head[:12]} changed=2 tests=2{NO_EXTRAS}"
	calls = repo.gh_log.read_text(encoding="utf-8").splitlines()
	assert calls == [f"api repos/{REPO}/actions/workflows/ci.yml/runs?branch=main&status=completed&per_page=30"]



def test_integration_branch_push_reads_its_own_branch_runs(repo: Repo) -> None:
	"""Issue #10927: an orchestrator/project-* push diffs against that branch's last green push run."""
	branch = "orchestrator/project-42"
	repo.git("checkout", "-q", "-b", branch)
	integration_base = repo.commit("integration push 1", files={"src/a.sh": "echo 1\n"})
	head = repo.commit("integration push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(
		_run(integration_base, head_branch=branch, created="2026-11-26T01:00:00Z",
			path=f".github/workflows/ci.yml@refs/heads/{branch}"),
		# A red main run that finished later is another branch's result: ignored.
		_run(repo.base, conclusion="failure", created="2026-11-26T02:00:00Z"),
	)
	proc, outputs = repo.run("select", CI_MAIN_DELTA_BRANCH=branch)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == UNSHARDED
	# Only src/b.sh changed since the integration branch's own green base.
	assert repo.listed() == ["tests/test_b.py", "tests/test_ci_job_split_contract.py"]
	assert _terminal(proc) == (
		f"CI_MAIN_DELTA mode=select outcome=ok reason=selected base={integration_base[:12]} head={head[:12]} changed=1 tests=1{NO_EXTRAS}"
	)
	calls = repo.gh_log.read_text(encoding="utf-8").splitlines()
	assert calls == [f"api repos/{REPO}/actions/workflows/ci.yml/runs?branch=orchestrator%2Fproject-42&status=completed&per_page=30"]


def test_integration_branch_first_push_runs_the_full_suite(repo: Repo) -> None:
	"""Issue #10927: no green run on the branch yet, so the selection cannot be trusted."""
	branch = "orchestrator/project-43"
	repo.git("checkout", "-q", "-b", branch)
	repo.commit("integration push 1", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", CI_MAIN_DELTA_BRANCH=branch)
	assert outputs == {"full_required": "true"}
	assert "reason=no_green_base" in _terminal(proc)


@pytest.mark.parametrize("branch", ["orchestrator/a..b", "-orchestrator/project-1", "orchestrator/project 1", "orchestrator/project-1&x=y"])
def test_invalid_branch_runs_the_full_suite_without_a_read(repo: Repo, branch: str) -> None:
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", CI_MAIN_DELTA_BRANCH=branch)
	assert outputs == {"full_required": "true"}
	assert "reason=invalid_input" in _terminal(proc)
	assert repo.gh_log.read_text(encoding="utf-8") == ""


def _pr_merge(repo: Repo) -> tuple[str, str]:
	"""A PR head on a side branch and the merge ref GitHub would build: main moved too."""
	repo.git("checkout", "-q", "-b", "feature")
	pr_head = repo.commit("pr change", files={"src/a.sh": "echo pr\n"})
	repo.git("checkout", "-q", "main")
	repo.commit("main moved", files={"src/b.sh": "echo main\n"})
	repo.git("merge", "-q", "--no-ff", "-m", "merge ref", "feature")
	return pr_head, repo.git("rev-parse", "HEAD")


def test_pr_mode_selects_only_what_the_pr_changes(repo: Repo) -> None:
	pr_head, merge = _pr_merge(repo)
	# A red main does not matter in PR mode: no runs are read.
	repo.runs(_run(repo.base, conclusion="failure"))
	proc, outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="true", CI_MAIN_DELTA_HEAD_SHA=pr_head)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == UNSHARDED
	# src/b.sh changed only on main's side of the merge ref, so test_b is not selected.
	assert repo.listed() == ["tests/test_a.py", "tests/test_ci_job_split_contract.py"]
	assert "outcome=ok reason=selected" in _terminal(proc)
	assert repo.gh_log.read_text(encoding="utf-8") == ""
	assert merge != pr_head


def test_pr_mode_select_in_a_depth_two_clone_matches_a_full_clone(repo: Repo) -> None:
	"""Issue #12302: the PR-delta checkout fetches depth 2; select must not need more."""
	pr_head, merge = _pr_merge(repo)
	proc, outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="true", CI_MAIN_DELTA_HEAD_SHA=pr_head)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	full_listed = repo.listed()
	assert "outcome=ok reason=selected" in _terminal(proc)
	clone = repo.tmp / "shallow"
	subprocess.run(
		["git", "clone", "-q", "--depth", "2", "--no-local", f"file://{repo.root}", str(clone)],
		env=repo.env, check=True, capture_output=True, text=True,
	)
	repo.root = clone
	assert repo.git("rev-parse", "--is-shallow-repository") == "true"
	assert repo.git("rev-parse", "HEAD") == merge
	repo.tests_file.write_text("", encoding="utf-8")
	shallow_proc, shallow_outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="true", CI_MAIN_DELTA_HEAD_SHA=pr_head)
	assert shallow_proc.returncode == 0, shallow_proc.stdout + shallow_proc.stderr
	assert shallow_outputs == outputs == UNSHARDED
	assert repo.listed() == full_listed == ["tests/test_a.py", "tests/test_ci_job_split_contract.py"]
	assert "outcome=ok reason=selected" in _terminal(shallow_proc)
	assert repo.gh_log.read_text(encoding="utf-8") == ""


def test_pr_mode_refuses_a_merge_ref_that_does_not_carry_the_certified_head(repo: Repo) -> None:
	pr_head, _merge = _pr_merge(repo)
	main_parent = repo.git("rev-parse", "HEAD^1")
	proc, outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="true", CI_MAIN_DELTA_HEAD_SHA=main_parent)
	assert outputs == {"full_required": "true"} and "reason=pr_head_mismatch" in _terminal(proc)
	# HEAD that is not a merge commit (a plain push checkout) is refused too.
	repo.git("checkout", "-q", "feature")
	proc, outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="true", CI_MAIN_DELTA_HEAD_SHA=pr_head)
	assert outputs == {"full_required": "true"} and "reason=pr_head_mismatch" in _terminal(proc)
	assert repo.gh_log.read_text(encoding="utf-8") == ""


def test_pr_mode_off_keeps_the_push_behaviour(repo: Repo) -> None:
	_pr_merge(repo)
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", CI_MAIN_DELTA_PR_MODE="false")
	assert outputs == UNSHARDED, proc.stdout + proc.stderr
	assert repo.listed() == ["tests/test_a.py", "tests/test_b.py", "tests/test_ci_job_split_contract.py"]
	assert len(repo.gh_log.read_text(encoding="utf-8").splitlines()) == 1


def test_scheduled_run_is_a_base_and_other_events_and_cancelled_runs_are_ignored(repo: Repo) -> None:
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(
		_run(repo.base, created="2026-11-26T00:00:00Z"),
		_run(mid, event="schedule", created="2026-11-26T01:00:00Z"),
		_run(mid, event="workflow_dispatch", conclusion="failure", created="2026-11-26T02:00:00Z"),
		_run(mid, conclusion="cancelled", created="2026-11-26T03:00:00Z"),
		_run(mid, conclusion="failure", created="2026-11-26T04:00:00Z", path=".github/workflows/other.yml"),
		_run(mid, conclusion="failure", created="2026-11-26T05:00:00Z", head_branch="stable"),
	)
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED, proc.stdout
	assert repo.listed() == ["tests/test_b.py", "tests/test_ci_job_split_contract.py"]
	assert f"base={mid[:12]}" in _terminal(proc)


def test_head_equal_to_base_runs_only_the_structure_tests(repo: Repo) -> None:
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED
	assert repo.listed() == ["tests/test_ci_job_split_contract.py"]
	assert "outcome=ok reason=no_changes" in _terminal(proc)


def test_deleted_test_is_skipped(repo: Repo) -> None:
	repo.git("rm", "-q", "tests/test_a.py")
	repo.commit("drop test")
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED, proc.stdout
	assert repo.listed() == ["tests/test_ci_job_split_contract.py"]


@pytest.mark.parametrize(
	("setup", "reason"),
	[
		("no_runs", "no_green_base"),
		("only_cancelled", "no_green_base"),
		("red_newest", "base_red"),
		("invalid_response", "invalid_response"),
		("bad_sha", "no_green_base"),
		("read_failed", "read_failed"),
	],
)
def test_untrusted_range_runs_the_full_suite(repo: Repo, setup: str, reason: str) -> None:
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	env: dict[str, str] = {}
	if setup == "no_runs":
		repo.runs()
	elif setup == "only_cancelled":
		repo.runs(_run(repo.base, conclusion="cancelled"))
	elif setup == "red_newest":
		repo.runs(_run(repo.base, created="2026-11-26T00:00:00Z"), _run(repo.base, event="schedule", conclusion="failure", created="2026-11-26T01:00:00Z"))
	elif setup == "invalid_response":
		repo.response.write_text("[]", encoding="utf-8")
	elif setup == "bad_sha":
		repo.runs(_run("not-a-sha"))
	elif setup == "read_failed":
		env["FAKE_GH_EXIT"] = "1"
	proc, outputs = repo.run("select", **env)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert f"outcome=full_required reason={reason} " in _terminal(proc)


def test_base_is_the_run_that_finished_last(repo: Repo) -> None:
	# A scheduled full run created before a delta push run but finishing red
	# after it is the branch's result: the overlap must not hide it.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(
		_run(repo.base, event="schedule", conclusion="failure", created="2026-11-26T22:30:00Z", updated_at="2026-11-26T22:55:00Z"),
		_run(mid, created="2026-11-26T22:35:00Z", updated_at="2026-11-26T22:45:00Z"),
	)
	proc, outputs = repo.run("select")
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=base_red " in _terminal(proc)


def test_read_is_retried_before_read_failed(repo: Repo) -> None:
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	proc, outputs = repo.run("select", FAKE_GH_EXIT="1")
	assert outputs == {"full_required": "true"}
	assert "reason=read_failed " in _terminal(proc)
	assert len(repo.gh_log.read_text(encoding="utf-8").splitlines()) == 3
	assert "CI_MAIN_DELTA mode=select outcome=note reason=read_failed_category category=other" in proc.stdout


@pytest.mark.parametrize(
	("stderr", "category"),
	[("HTTP 403: Resource not accessible by integration", "auth"), ("HTTP 404: Not Found", "not_found"), ("timeout", "other")],
)
def test_read_failure_names_a_category_without_stderr(repo: Repo, stderr: str, category: str) -> None:
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	proc, outputs = repo.run("select", FAKE_GH_EXIT="1", FAKE_GH_STDERR=stderr)
	assert outputs == {"full_required": "true"}
	assert f"reason=read_failed_category category={category}" in proc.stdout
	assert stderr not in proc.stdout


def test_green_push_that_chose_its_base_before_a_red_run_finished_does_not_clear_it(repo: Repo) -> None:
	# The scheduled full run S is created first and is still running when the
	# delta push P selects its base; S then fails, and P finishes green after
	# it. P never retested what S found broken, so the base stays red.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	scheduled = _run(repo.base, event="schedule", conclusion="failure", created="2026-11-26T22:30:00Z", updated_at="2026-11-26T22:40:00Z")
	delta = _run(mid, created="2026-11-26T22:35:00Z", updated_at="2026-11-26T22:45:00Z")
	repo.runs(scheduled, delta)
	proc, outputs = repo.run("select")
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=base_red " in _terminal(proc)


def test_green_run_created_after_the_red_run_finished_clears_it(repo: Repo) -> None:
	# A run created after the red run finished saw base_red and ran the full
	# suite, so its green result is a full-suite green.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	later = repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.commit("push 3", files={"src/a.sh": "echo 3\n"})
	repo.runs(
		_run(repo.base, event="schedule", conclusion="failure", created="2026-11-26T22:30:00Z", updated_at="2026-11-26T22:40:00Z"),
		_run(mid, created="2026-11-26T22:35:00Z", updated_at="2026-11-26T22:45:00Z"),
		_run(later, created="2026-11-26T22:41:00Z", updated_at="2026-11-26T22:50:00Z"),
	)
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED, proc.stdout
	assert f"outcome=ok reason=selected base={later[:12]} " in _terminal(proc)


def test_green_push_queued_behind_the_red_run_clears_it(repo: Repo) -> None:
	# P2 was pushed while P1 was running, waited in `ci-push-main` and only
	# started (and read its base) after P1 finished red, so it saw base_red
	# and ran the full suite: its green clears the red although it was
	# created before P1 finished.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	queued = repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.commit("push 3", files={"src/a.sh": "echo 3\n"})
	repo.runs(
		_run(mid, conclusion="failure", created="2026-11-26T10:00:00Z", run_started_at="2026-11-26T10:00:05Z", updated_at="2026-11-26T10:30:00Z"),
		_run(queued, created="2026-11-26T10:15:00Z", run_started_at="2026-11-26T10:30:05Z", updated_at="2026-11-26T11:00:00Z"),
	)
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED, proc.stdout
	assert f"outcome=ok reason=selected base={queued[:12]} " in _terminal(proc)


def test_partial_rerun_of_a_delta_push_does_not_clear_a_red_run(repo: Repo) -> None:
	# A "re-run failed jobs" of the delta push (run_attempt 2) gets a new
	# run_started_at after the red full run finished but reuses the first
	# attempt's full_required=false: it counts from created_at and stays red.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(
		_run(repo.base, event="schedule", conclusion="failure", created="2026-11-26T22:30:00Z", updated_at="2026-11-26T22:40:00Z"),
		_run(mid, created="2026-11-26T22:35:00Z", run_started_at="2026-11-26T23:00:00Z", run_attempt=2, updated_at="2026-11-26T23:10:00Z"),
	)
	proc, outputs = repo.run("select")
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=base_red " in _terminal(proc)


def test_neutral_run_does_not_keep_an_earlier_red_base(repo: Repo) -> None:
	# A neutral conclusion is neither red nor green: it never makes a base red
	# for later runs, and it is never a green base itself.
	mid = repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(
		_run(repo.base, conclusion="neutral", created="2026-11-26T10:00:00Z", updated_at="2026-11-26T10:30:00Z"),
		_run(mid, created="2026-11-26T10:10:00Z", updated_at="2026-11-26T10:40:00Z"),
	)
	proc, outputs = repo.run("select")
	assert outputs == UNSHARDED, proc.stdout
	assert f"base={mid[:12]} " in _terminal(proc)


def test_missing_wiring_list_runs_the_full_suite(repo: Repo) -> None:
	(repo.root / "scripts" / "ci_sync_quick.sh").unlink()
	repo.commit("drop the wiring list", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select")
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=wiring_list_missing " in _terminal(proc)


@pytest.mark.parametrize("mode", ["select", "run-tests"])
def test_unwritable_output_fails_the_job(repo: Repo, mode: str) -> None:
	# A lost full_required output would render as "false", which lint accepts.
	repo.runs(_run(repo.base))
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run(mode, GITHUB_OUTPUT=str(repo.tmp))
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "reason=output_write_failed" in proc.stdout


def test_base_not_ancestor_runs_the_full_suite(repo: Repo) -> None:
	repo.git("checkout", "-q", "-b", "side")
	side = repo.commit("side", files={"src/a.sh": "side\n"})
	repo.git("checkout", "-q", "main")
	repo.commit("main", files={"src/b.sh": "main\n"})
	repo.runs(_run(side))
	proc, outputs = repo.run("select")
	assert outputs == {"full_required": "true"}
	assert "reason=base_not_ancestor" in _terminal(proc)


def test_head_mismatch_and_invalid_input_run_the_full_suite(repo: Repo) -> None:
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", CI_MAIN_DELTA_HEAD_SHA="f" * 40)
	assert outputs == {"full_required": "true"} and "reason=head_mismatch" in _terminal(proc)
	proc, outputs = repo.run("select", CI_MAIN_DELTA_REPOSITORY="bad repo")
	assert outputs == {"full_required": "true"} and "reason=invalid_input" in _terminal(proc)
	assert repo.gh_log.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
	("env", "reason"),
	[
		({"FAKE_SELECTOR_MODE": "fail"}, "selector_failed"),
		({"FAKE_SELECTOR_MODE": "badjson"}, "selector_failed"),
		({"FAKE_SELECTOR_MODE": "nonlist"}, "selection_invalid"),
		({"FAKE_SELECTOR_MODE": "nonobject"}, "selection_invalid"),
		# A missing or null affected_tests is an unknown selection, not an empty one.
		({"FAKE_SELECTOR_MODE": "nokey"}, "selection_invalid"),
		({"FAKE_SELECTOR_MODE": "null"}, "selection_invalid"),
		({"FAKE_SELECTOR_EXTRA": "tests/../scripts/x.py"}, "selection_invalid"),
		({"FAKE_SELECTOR_EXTRA": "scripts/ci_main_delta.sh"}, "selection_invalid"),
		({"FAKE_SELECTOR_EXTRA": "tests/test_orchestrate_poll_process.py", **SWITCH_OFF}, "sharded_test_selected"),
		({"FAKE_SELECTOR_EXTRA": "tests/test_workflow_failure_heal.py", **SWITCH_OFF}, "sharded_test_selected"),
		({"FAKE_SELECTOR_EXTRA": "tests/test_review_merge_train.py", **SWITCH_OFF}, "sharded_test_selected"),
		# Sharding off (upper bound at or below the cap): over_cap as before.
		({"MAIN_PUSH_DELTA_MAX_TEST_FILES": "1", "MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES": "1"}, "over_cap"),
	],
)
def test_untrusted_selection_runs_the_full_suite(repo: Repo, env: dict, reason: str) -> None:
	repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", **env)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert f"reason={reason} " in _terminal(proc)


def test_cap_within_limit_and_invalid_cap_default(repo: Repo) -> None:
	repo.commit("push 1", files={"src/a.sh": "echo 1\n"})
	repo.commit("push 2", files={"src/b.sh": "echo 2\n"})
	repo.runs(_run(repo.base))
	_proc, outputs = repo.run("select", MAIN_PUSH_DELTA_MAX_TEST_FILES="2")
	assert outputs == UNSHARDED
	proc, outputs = repo.run("select", MAIN_PUSH_DELTA_MAX_TEST_FILES="0")
	assert outputs == UNSHARDED
	assert "CI_MAIN_DELTA mode=select outcome=note reason=cap_invalid_default cap=60" in proc.stdout


# --- sharding (issue #10316) -------------------------------------------------


def _generated(repo: Repo, count: int) -> list[str]:
	"""`count` passing test files the fake selector returns for one docs change."""
	paths = [f"tests/test_gen_{i:03d}.py" for i in range(count)]
	for rel in paths:
		(repo.root / rel).write_text(PASSING_TEST, encoding="utf-8")
	repo.commit("docs", files={"docs.md": f"{count}\n"})
	repo.runs(_run(repo.base))
	return paths


@pytest.mark.parametrize(("count", "shards"), [(90, 3), (125, 5), (227, 8), (61, 3), (240, 8)])
def test_over_cap_selection_runs_as_shards(repo: Repo, count: int, shards: int) -> None:
	# The recorded over-cap pushes (tests=90, 125, 227) with the defaults.
	paths = _generated(repo, count)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == str(shards)
	assert json.loads(outputs["shard_indexes"]) == list(range(shards))
	# Issue #11601: shard_tests is weight balanced (every file here weighs 1),
	# the list file keeps the selection order.
	assert sorted(json.loads(outputs["shard_tests"])) == sorted([*paths, STRUCTURE_TEST])
	assert repo.listed() == [*paths, STRUCTURE_TEST]
	# full_required is written last, after every shard output.
	assert list(outputs) == ["shard_count", "shard_indexes", "shard_tests", "worker_tests", "worker_tools", "delta_owner_jobs", "full_required"]
	line = _terminal(proc)
	assert line == (f"CI_MAIN_DELTA mode=select outcome=ok reason=selected_sharded base={repo.base[:12]} "
		# The range adds the generated files and docs.md.
		f"head={repo.git('rev-parse', 'HEAD')[:12]} changed={count + 1} tests={count} shards={shards}{NO_EXTRAS}")


@pytest.mark.parametrize(
	("count", "env"),
	[
		(241, {}),
		# An upper bound at or below the cap turns sharding off.
		(61, {"MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES": "60"}),
		(90, {"MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES": "80"}),
	],
)
def test_selection_above_the_shard_bound_runs_the_full_suite(repo: Repo, count: int, env: dict) -> None:
	paths = _generated(repo, count)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), **env)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert "outcome=full_required reason=over_cap " in _terminal(proc)


def test_invalid_shard_settings_fall_back_to_their_defaults(repo: Repo) -> None:
	paths = _generated(repo, 90)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths),
		MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES="abc", MAIN_PUSH_DELTA_SHARD_TEST_FILES="0")
	assert outputs["shard_count"] == "3", proc.stdout
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_cap_invalid_default shard_cap=240" in proc.stdout
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_files_invalid_default shard_files=30" in proc.stdout


def test_per_shard_budget_sets_the_shard_count(repo: Repo) -> None:
	paths = _generated(repo, 90)
	_proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_TEST_FILES="45")
	assert outputs["shard_count"] == "2"
	# Clamped to 8 however small the budget.
	_proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_TEST_FILES="1")
	assert outputs["shard_count"] == "8"


def test_sharded_test_in_a_sharded_selection_still_runs_the_full_suite(repo: Repo) -> None:
	paths = _generated(repo, 90)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join([*paths, "tests/test_orchestrate_poll_process.py"]), **SWITCH_OFF)
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=sharded_test_selected " in _terminal(proc)


def test_shards_cover_every_selected_file_exactly_once(repo: Repo) -> None:
	paths = _generated(repo, 125)
	_proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	count = int(outputs["shard_count"])
	assert count == 5
	seen: list[str] = []
	for index in range(count):
		proc, shard_outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX=str(index), CI_MAIN_DELTA_SHARD_COUNT=outputs["shard_count"],
			CI_MAIN_DELTA_SHARD_TESTS_JSON=outputs["shard_tests"])
		assert proc.returncode == 0, proc.stdout + proc.stderr
		# A shard leg writes no step output.
		assert shard_outputs == {}
		assert f"shard={index}/{count}" in proc.stdout
		assert "outcome=ok reason=tests_passed" in _terminal(proc)
		seen += repo.listed()
	assert sorted(seen) == sorted(json.loads(outputs["shard_tests"]))
	assert len(seen) == len(set(seen))


# --- weight-balanced shards (issue #11601) ------------------------------------


def _test_body(definitions: int) -> str:
	return "".join(f"def test_{i:04d}():\n\tassert True\n" for i in range(definitions))


def _weighted(repo: Repo, count: int, definitions: int, heavy: dict[int, int] | None = None) -> list[str]:
	"""`count` passing test files with `definitions` tests each (`heavy` overrides by index)."""
	paths = [f"tests/test_gen_{i:03d}.py" for i in range(count)]
	for index, rel in enumerate(paths):
		(repo.root / rel).write_text(_test_body((heavy or {}).get(index, definitions)), encoding="utf-8")
	repo.commit("docs", files={"docs.md": f"{count}\n"})
	repo.runs(_run(repo.base))
	return paths


def test_heavy_files_land_in_different_shards(repo: Repo) -> None:
	# Positions 0, 3 and 6 all fall in leg 0 of 3 under a plain round robin
	# over the selection order.
	heavy_paths = {"tests/test_gen_000.py", "tests/test_gen_003.py", "tests/test_gen_006.py"}
	paths = _weighted(repo, 90, 1, heavy={0: 200, 3: 200, 6: 200})
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "3", proc.stdout
	shard_tests = json.loads(outputs["shard_tests"])
	assert sorted(shard_tests) == sorted([*paths, STRUCTURE_TEST])
	legs: list[list[str]] = []
	for index in range(3):
		shard_proc, _shard_outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX=str(index), CI_MAIN_DELTA_SHARD_COUNT="3",
			CI_MAIN_DELTA_SHARD_TESTS_JSON=outputs["shard_tests"])
		assert shard_proc.returncode == 0, shard_proc.stdout + shard_proc.stderr
		legs.append(repo.listed())
	for leg in legs:
		assert len(heavy_paths.intersection(leg)) == 1, legs
	seen = [path for leg in legs for path in leg]
	assert sorted(seen) == sorted(shard_tests)
	assert len(seen) == len(set(seen))
	sizes = [len(leg) for leg in legs]
	assert max(sizes) - min(sizes) <= 1
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight weight=688 shard_weight=600 shard_weights=" in proc.stdout
	# Deterministic: the same selection gives the same order.
	_proc, again = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert again["shard_tests"] == outputs["shard_tests"]


# Issue #11937: headroom 0 keeps the issue #11601 numbers below.
NO_HEADROOM = {"MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT": "0"}


def test_shard_weight_raises_the_shard_count(repo: Repo) -> None:
	# 70 files alone give 3 shards; 2,801 test definitions need 5 of 600.
	paths = _weighted(repo, 70, 40)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), **NO_HEADROOM)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "5"
	assert json.loads(outputs["shard_indexes"]) == list(range(5))
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight weight=2801 shard_weight=600 shard_weights=" in proc.stdout
	line = _terminal(proc)
	assert line.endswith(f"tests=70 shards=5{NO_EXTRAS}"), line
	assert " reason=selected_sharded " in line


def test_shard_weight_above_the_shard_limit_runs_the_full_suite(repo: Repo) -> None:
	paths = _weighted(repo, 70, 80)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), **NO_HEADROOM)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight_over_cap weight=5601 shard_weight=600 shards_needed=10" in proc.stdout
	assert "outcome=full_required reason=over_cap " in _terminal(proc)


@pytest.mark.parametrize("value", ["abc", "0", "1000000", "-5"])
def test_invalid_shard_weight_falls_back_to_its_default(repo: Repo, value: str) -> None:
	paths = _weighted(repo, 70, 40)
	_proc, expected = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT="600", **NO_HEADROOM)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT=value, **NO_HEADROOM)
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_weight_invalid_default shard_weight=600" in proc.stdout
	assert outputs == expected
	assert outputs["shard_count"] == "5"


def test_valid_shard_weight_is_used(repo: Repo) -> None:
	paths = _weighted(repo, 70, 40)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT="1000", **NO_HEADROOM)
	assert outputs["shard_count"] == "3", proc.stdout
	assert "shard_weight_invalid_default" not in proc.stdout


# --- deadline headroom (issue #11937) -----------------------------------------


def test_default_headroom_raises_the_shard_count(repo: Repo) -> None:
	# 2,801 definitions over a leg weight of 600 x 75% = 450 need 7 legs.
	paths = _weighted(repo, 70, 40)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "7", proc.stdout
	note = next(line for line in proc.stdout.splitlines() if " reason=shard_weight " in line)
	assert note.startswith("CI_MAIN_DELTA mode=select outcome=note reason=shard_weight weight=2801 shard_weight=600 shard_weights=")
	assert note.endswith(" leg_weight=450 headroom_pct=25"), note


def test_shard_headroom_sends_an_eight_leg_selection_to_the_full_suite(repo: Repo) -> None:
	# A synthetic shape modelled on run 51544200335 (its file names and
	# shard_weights were not in the evidence): 104 files, weight 4,265 fit
	# 8 legs of 600; with 450 per leg they need 10.
	paths = _weighted(repo, 104, 41)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert ("CI_MAIN_DELTA mode=select outcome=note reason=shard_weight_over_cap weight=4265 shard_weight=600 "
		"shards_needed=10 leg_weight=450") in proc.stdout
	assert "outcome=full_required reason=over_cap " in _terminal(proc)


def test_zero_headroom_keeps_the_issue_11601_shard_count(repo: Repo) -> None:
	paths = _weighted(repo, 104, 41)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), **NO_HEADROOM)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "8", proc.stdout
	assert " leg_weight=600 headroom_pct=0" in proc.stdout
	assert "shard_headroom_invalid_default" not in proc.stdout


def test_overweight_leg_after_balancing_adds_a_leg(repo: Repo) -> None:
	# Issue #11937: weight 1,865 fits 5 legs of 450 on average, but six
	# 300-definition files leave one of 5 legs at 613; a sixth leg fits them.
	paths = _weighted(repo, 70, 1, heavy={index: 300 for index in range(6)})
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "6", proc.stdout
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_weight shards=5 leg_load=613 leg_weight=450" in proc.stdout
	note = next(line for line in proc.stdout.splitlines() if " reason=shard_weight " in line)
	weights = [int(value) for value in note.split(" shard_weights=", 1)[1].split(" ", 1)[0].split(",")]
	assert len(weights) == 6
	assert max(weights) <= 450, note
	assert sorted(json.loads(outputs["shard_tests"])) == sorted(paths + [STRUCTURE_TEST])


@pytest.mark.parametrize(("filler", "leg_load", "kept"), [(5, 576, True), (7, 630, False)])
def test_overweight_leg_at_the_shard_limit(repo: Repo, filler: int, leg_load: int, kept: bool) -> None:
	# Issue #11937: 231 files give 8 legs by file count. A 440-definition
	# file (just under the 450 leg weight) gets 28 filler files by its
	# round-robin quota, so no extra leg can bring its leg under 450. Within
	# MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT (600) the layout is kept; above it
	# the full suite runs.
	paths = _weighted(repo, 231, filler, heavy={0: 440})
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	if kept:
		assert outputs["full_required"] == "false"
		assert outputs["shard_count"] == "8", proc.stdout
		assert (f"CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_weight_kept shards=8 leg_load={leg_load} "
			"leg_weight=450") in proc.stdout
		assert "shard_leg_over_cap" not in proc.stdout
		assert sorted(json.loads(outputs["shard_tests"])) == sorted(paths + [STRUCTURE_TEST])
	else:
		assert outputs == {"full_required": "true"}
		assert (f"CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_cap shards=8 leg_load={leg_load} "
			"leg_weight=450") in proc.stdout
		assert "shard_leg_over_weight_kept" not in proc.stdout
		assert "outcome=full_required reason=over_cap " in _terminal(proc)


@pytest.mark.parametrize(("filler", "leg_load", "sharded"), [(5, 596, True), (7, 650, False)])
def test_heavy_top_leg_is_bounded_by_the_shard_weight(repo: Repo, filler: int, leg_load: int, sharded: bool) -> None:
	# Issue #11937: a 460-definition file is above the 450 leg weight but
	# within MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT (600). Its leg is left alone
	# up to 600; above it (filler stacked on the file) it is checked like any
	# other leg, so at 8 legs the full suite runs.
	paths = _weighted(repo, 231, filler, heavy={0: 460})
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	if sharded:
		assert outputs["full_required"] == "false"
		assert outputs["shard_count"] == "8", proc.stdout
		assert "shard_leg_over" not in proc.stdout
		note = next(line for line in proc.stdout.splitlines() if " reason=shard_weight " in line)
		weights = [int(value) for value in note.split(" shard_weights=", 1)[1].split(" ", 1)[0].split(",")]
		assert max(weights) == leg_load, note
	else:
		assert outputs == {"full_required": "true"}
		assert (f"CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_over_cap shards=8 leg_load={leg_load} "
			"leg_weight=450") in proc.stdout
		assert "shard_leg_over_weight_kept" not in proc.stdout
		assert "outcome=full_required reason=over_cap " in _terminal(proc)


def test_top_file_over_the_shard_weight_is_noted(repo: Repo) -> None:
	# Issue #11937: a 700-definition file is above MAIN_PUSH_DELTA_SHARD_TEST_WEIGHT;
	# files are never split, so its leg stays sharded and a note names it.
	paths = _weighted(repo, 231, 1, heavy={0: 700})
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert re.search(r"^CI_MAIN_DELTA mode=select outcome=note reason=shard_leg_top_over_budget leg=0 leg_load=\d+ top=700 "
		r"shard_weight=600$", proc.stdout, re.M), proc.stdout
	assert proc.stdout.count("reason=shard_leg_top_over_budget") == 1


@pytest.mark.parametrize("value", ["abc", "91", "-1", "100", "1e2"])
def test_invalid_shard_headroom_falls_back_to_its_default(repo: Repo, value: str) -> None:
	paths = _weighted(repo, 70, 40)
	_proc, expected = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT="25")
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths), MAIN_PUSH_DELTA_SHARD_WEIGHT_HEADROOM_PCT=value)
	assert "CI_MAIN_DELTA mode=select outcome=note reason=shard_headroom_invalid_default headroom_pct=25" in proc.stdout
	assert outputs == expected
	assert outputs["shard_count"] == "7"


def _weight(repo: Repo, path: str) -> str:
	proc = subprocess.run(["bash", "-c", 'source scripts/ci_main_delta.sh && ci_main_delta_test_weight "$1"', "_", path],
		cwd=repo.root, env=repo.env, capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	return proc.stdout


def test_test_weight_counts_definitions_and_never_follows_a_symlink(repo: Repo) -> None:
	(repo.root / "tests" / "test_heavy.py").write_text(
		_test_body(5) + "async def test_async():\n\tpass\nclass T:\n\tdef test_method(self):\n\t\tpass\n", encoding="utf-8")
	(repo.root / "tests" / "test_link.py").symlink_to(repo.root / "tests" / "test_heavy.py")
	(repo.root / "tests" / "test_shell.sh").write_text("test_one() {\n\t:\n}\nfunction test_two () {\n\t:\n}\nhelper() {\n\t:\n}\n", encoding="utf-8")
	(repo.root / "tests" / "test_empty.py").write_text("print('no tests')\n", encoding="utf-8")
	assert _weight(repo, "tests/test_heavy.py") == "7"
	assert _weight(repo, "tests/test_link.py") == "1"
	assert _weight(repo, "tests/test_shell.sh") == "2"
	assert _weight(repo, "tests/test_empty.py") == "1"
	assert _weight(repo, "tests/test_missing.py") == "1"


def test_test_weight_counts_parametrize_decorators(repo: Repo) -> None:
	(repo.root / "tests" / "test_param.py").write_text(
		"import pytest\n\n@pytest.mark.parametrize('x', [1, 2])\ndef test_one(x):\n\tassert x\n\ndef test_two():\n\tpass\n",
		encoding="utf-8")
	(repo.root / "tests" / "test_bare_param.py").write_text(
		"from pytest import mark\nparametrize = mark.parametrize\n\n@parametrize('x', [1, 2])\n@parametrize('y', [1, 2])\ndef test_one(x, y):\n\tpass\n",
		encoding="utf-8")
	# A shell file never counts decorators.
	(repo.root / "tests" / "test_param.sh").write_text("# @pytest.mark.parametrize(\ntest_one() {\n\t:\n}\n", encoding="utf-8")
	assert _weight(repo, "tests/test_param.py") == "3"
	assert _weight(repo, "tests/test_bare_param.py") == "3"
	assert _weight(repo, "tests/test_param.sh") == "1"


# --- declared test weight (issue #12155) --------------------------------------


def _weight_comment_rc(repo: Repo, path: str) -> int:
	proc = subprocess.run(["bash", "-c", 'source scripts/ci_main_delta.sh && ci_main_delta_weight_comment "$1" >/dev/null', "_", path],
		cwd=repo.root, env=repo.env, capture_output=True, text=True, timeout=60)
	assert proc.stdout == "" and proc.stderr == "", proc.stdout + proc.stderr
	return proc.returncode


def test_weight_comment_raises_the_test_weight(repo: Repo) -> None:
	(repo.root / "tests" / "test_declared.py").write_text(
		"#!/usr/bin/env python3\n# ci-delta-weight: 400\n" + _test_body(3), encoding="utf-8")
	(repo.root / "tests" / "test_declared.sh").write_text("#!/usr/bin/env bash\n#ci-delta-weight:50\ntest_one() {\n\t:\n}\n", encoding="utf-8")
	(repo.root / "tests" / "test_crlf.py").write_text("# ci-delta-weight: 600 \r\n" + _test_body(2), encoding="utf-8")
	# A symlink is never read, whatever its target declares.
	(repo.root / "tests" / "test_declared_link.py").symlink_to(repo.root / "tests" / "test_declared.py")
	assert _weight(repo, "tests/test_declared.py") == "400"
	assert _weight(repo, "tests/test_declared.sh") == "50"
	assert _weight(repo, "tests/test_crlf.py") == "600"
	assert _weight(repo, "tests/test_declared_link.py") == "1"
	assert _weight_comment_rc(repo, "tests/test_declared.py") == 0
	assert _weight_comment_rc(repo, "tests/test_a.py") == 1


@pytest.mark.parametrize("value", ["0", "601", "abc", "-5", "40.5", "0400", "", "1000"])
def test_weight_comment_invalid_values_are_ignored(repo: Repo, value: str) -> None:
	(repo.root / "tests" / "test_declared.py").write_text(f"# ci-delta-weight: {value}\n" + _test_body(4), encoding="utf-8")
	assert _weight(repo, "tests/test_declared.py") == "4"
	assert _weight_comment_rc(repo, "tests/test_declared.py") == 2


def test_weight_comment_below_the_definition_count_keeps_the_count(repo: Repo) -> None:
	(repo.root / "tests" / "test_declared.py").write_text("# ci-delta-weight: 2\n" + _test_body(5), encoding="utf-8")
	assert _weight(repo, "tests/test_declared.py") == "5"


def test_weight_comment_invalid_value_is_noted_once_without_the_raw_value(repo: Repo) -> None:
	paths = _weighted(repo, 70, 1)
	(repo.root / paths[0]).write_text("# ci-delta-weight: 9999zz\n" + _test_body(1), encoding="utf-8")
	repo.commit("declare", files={"docs.md": "declare\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	notes = [line for line in proc.stdout.splitlines() if "reason=weight_comment_invalid" in line]
	assert notes == [f"CI_MAIN_DELTA mode=select outcome=note reason=weight_comment_invalid path={paths[0]}"], proc.stdout
	assert "9999zz" not in proc.stdout + proc.stderr


def test_weight_comment_after_line_40_is_ignored(repo: Repo) -> None:
	on_40 = "#!/usr/bin/env python3\n" + "# filler\n" * 38 + "# ci-delta-weight: 400\n" + _test_body(3)
	on_41 = "#!/usr/bin/env python3\n" + "# filler\n" * 39 + "# ci-delta-weight: 400\n" + _test_body(3)
	assert on_40.splitlines()[39] == "# ci-delta-weight: 400"
	assert on_41.splitlines()[40] == "# ci-delta-weight: 400"
	(repo.root / "tests" / "test_line40.py").write_text(on_40, encoding="utf-8")
	(repo.root / "tests" / "test_line41.py").write_text(on_41, encoding="utf-8")
	assert _weight(repo, "tests/test_line40.py") == "400"
	assert _weight(repo, "tests/test_line41.py") == "3"


def test_weight_comment_heavy_file_keeps_its_leg_within_the_leg_weight(repo: Repo) -> None:
	# File 0 declares 400 (one definition), files 1-30 hold 31 definitions,
	# files 31-69 one. By definitions alone the weight is 971 (3 legs of
	# 450); with the declared 400 the 1,370 weight needs 4, and the heavy
	# file's leg takes only the one-definition fillers.
	paths = _weighted(repo, 70, 1, heavy={index: 31 for index in range(1, 31)})
	heavy = paths[0]
	(repo.root / heavy).write_text("# ci-delta-weight: 400\n" + _test_body(1), encoding="utf-8")
	repo.commit("declare", files={"docs.md": "declare\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join(paths))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["full_required"] == "false"
	assert outputs["shard_count"] == "4", proc.stdout
	note = next(line for line in proc.stdout.splitlines() if " reason=shard_weight " in line)
	assert " weight=1370 " in note, note
	weights = [int(value) for value in note.split(" shard_weights=", 1)[1].split(" ", 1)[0].split(",")]
	assert len(weights) == 4
	assert max(weights) <= 450, note
	shard_tests = json.loads(outputs["shard_tests"])
	light = set(paths[31:]) | {STRUCTURE_TEST}
	legs: list[list[str]] = []
	for index in range(4):
		shard_proc, _shard_outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX=str(index), CI_MAIN_DELTA_SHARD_COUNT="4",
			CI_MAIN_DELTA_SHARD_TESTS_JSON=outputs["shard_tests"])
		assert shard_proc.returncode == 0, shard_proc.stdout + shard_proc.stderr
		legs.append(repo.listed())
	heavy_legs = [leg for leg in legs if heavy in leg]
	assert len(heavy_legs) == 1, legs
	assert set(heavy_legs[0]) - {heavy} <= light, heavy_legs[0]
	seen = [path for leg in legs for path in leg]
	assert sorted(seen) == sorted(shard_tests) == sorted([*paths, STRUCTURE_TEST])
	assert len(seen) == len(set(seen))


def _shard_file_note(repo: Repo, path: str, secs_ago: int) -> str:
	script = 'source scripts/ci_main_delta.sh && ci_main_delta_shard_file_note "$1" "$(( $(date -u +%s) - $2 ))" 0'
	proc = subprocess.run(["bash", "-c", script, "_", path, str(secs_ago)],
		cwd=repo.root, env=repo.env, capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	return proc.stdout


def test_shard_file_underweight_note(repo: Repo) -> None:
	(repo.root / "tests" / "test_slow.py").write_text(_test_body(5), encoding="utf-8")
	out = _shard_file_note(repo, "tests/test_slow.py", 200)
	lines = out.splitlines()
	assert len(lines) == 2, out
	assert re.fullmatch(r"CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_file_secs path=tests/test_slow\.py secs=20[0-2] rc=0", lines[0]), out
	assert re.fullmatch(r"CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_file_underweight path=tests/test_slow\.py secs=20[0-2] weight=5",
		lines[1]), out
	# A short run is never underweight.
	assert "shard_file_underweight" not in _shard_file_note(repo, "tests/test_slow.py", 10)
	# A correctly declared file is not noted.
	(repo.root / "tests" / "test_slow.py").write_text("# ci-delta-weight: 400\n" + _test_body(5), encoding="utf-8")
	out = _shard_file_note(repo, "tests/test_slow.py", 200)
	assert "reason=shard_file_secs path=tests/test_slow.py" in out
	assert "shard_file_underweight" not in out
	# A path ci_main_delta_path_ok rejects reaches no log line at all.
	assert _shard_file_note(repo, "scripts/ci_main_delta.sh", 200) == ""


def test_slow_real_test_files_carry_a_weight_comment() -> None:
	expected = {"tests/test_heal_intake_dedup_gate.py": "400", "tests/test_workflow_failure_heal_scope_tests.py": "160"}
	env = _clean_env_minimal()
	for rel, weight in expected.items():
		head = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()[:40]
		assert f"# ci-delta-weight: {weight}" in head, rel
		proc = subprocess.run(["bash", "-c", 'source scripts/ci_main_delta.sh && ci_main_delta_test_weight "$1"', "_", rel],
			cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert proc.stdout == weight, rel


def _clean_env_minimal() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith(("CI_MAIN_DELTA", "MAIN_PUSH_DELTA"))}
	env.pop("BASH_ENV", None)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def test_red_shard_fails_while_the_others_pass(repo: Repo) -> None:
	(repo.root / "tests" / "test_a.py").write_text(FAILING_TEST, encoding="utf-8")
	tests = json.dumps(["tests/test_a.py", "tests/test_b.py", STRUCTURE_TEST])
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="0", CI_MAIN_DELTA_SHARD_COUNT="2", CI_MAIN_DELTA_SHARD_TESTS_JSON=tests)
	assert proc.returncode == 1, proc.stdout
	assert outputs == {}
	assert repo.listed() == ["tests/test_a.py", STRUCTURE_TEST]
	assert "outcome=fail reason=tests_failed" in _terminal(proc)
	proc, _outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="1", CI_MAIN_DELTA_SHARD_COUNT="2", CI_MAIN_DELTA_SHARD_TESTS_JSON=tests)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert repo.listed() == ["tests/test_b.py"]


def test_timed_out_shard_fails_and_never_asks_for_the_full_suite(repo: Repo) -> None:
	stub = repo.bin / "timeout"
	stub.write_text("#!/bin/sh\nexit 124\n", encoding="utf-8")
	stub.chmod(0o755)
	tests = json.dumps(["tests/test_a.py", "tests/test_b.py"])
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="0", CI_MAIN_DELTA_SHARD_COUNT="2", CI_MAIN_DELTA_SHARD_TESTS_JSON=tests)
	assert proc.returncode == 1
	assert outputs == {}
	assert "outcome=fail reason=shard_timed_out" in _terminal(proc)
	# Issue #11937: the note names the first file, whose call returned 124.
	assert "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_timed_out_file path=tests/test_a.py" in proc.stdout


def test_timed_out_shard_names_the_running_file(repo: Repo) -> None:
	real_timeout = shutil.which("timeout")
	assert real_timeout, "coreutils timeout is required"
	stub = repo.bin / "timeout"
	stub.write_text(
		"#!/bin/sh\nfor arg in \"$@\"; do\n\tcase \"$arg\" in tests/test_b.py) exit 124 ;; esac\ndone\n"
		f"exec {real_timeout} \"$@\"\n", encoding="utf-8")
	stub.chmod(0o755)
	# Leg 0 of 2 holds positions 0 and 2: two pytest files.
	tests = json.dumps(["tests/test_a.py", "tests/test_workflow_failure_heal.py", "tests/test_b.py", "tests/test_review_merge_train.py"])
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="0", CI_MAIN_DELTA_SHARD_COUNT="2", CI_MAIN_DELTA_SHARD_TESTS_JSON=tests)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert outputs == {}
	assert repo.listed() == ["tests/test_a.py", "tests/test_b.py"]
	assert re.search(r"^CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_file_secs path=tests/test_a\.py secs=\d+ rc=0$", proc.stdout, re.M), proc.stdout
	assert "reason=shard_file_secs path=tests/test_b.py secs=" in proc.stdout
	lines = [line for line in proc.stdout.splitlines() if line.startswith("CI_MAIN_DELTA ")]
	assert lines[-2] == "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_timed_out_file path=tests/test_b.py"
	assert "outcome=fail reason=shard_timed_out " in lines[-1]
	assert "::error::Delta test shard 0/2 ran out of time." in proc.stdout


@pytest.mark.parametrize(
	("index", "count", "tests"),
	[
		("0", "1", '["tests/test_a.py"]'),
		("0", "9", '["tests/test_a.py"]'),
		("0", "", '["tests/test_a.py"]'),
		("x", "2", '["tests/test_a.py"]'),
		("2", "2", '["tests/test_a.py"]'),
		("", "2", '["tests/test_a.py"]'),
		("0", "2", "not json"),
		("0", "2", ""),
		("0", "2", "[]"),
		("0", "2", '{"path": "tests/test_a.py"}'),
		("0", "2", "[1]"),
		("0", "2", '["tests/test_a.py\\nrm -rf /"]'),
		("0", "2", '["tests/../scripts/x.py"]'),
		("0", "2", '["scripts/ci_main_delta.sh"]'),
		("0", "2", '["tests/test_a.py; true"]'),
	],
)
def test_run_shard_rejects_bad_input(repo: Repo, index: str, count: str, tests: str) -> None:
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX=index, CI_MAIN_DELTA_SHARD_COUNT=count, CI_MAIN_DELTA_SHARD_TESTS_JSON=tests)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert outputs == {}
	assert "CI_MAIN_DELTA mode=run_shard outcome=fail reason=shard_input_invalid " in _terminal(proc)


# --- shard legs on four pytest-xdist workers (issue #12259) -----------------

# Logs each `timeout` call and exits with the code FAKE_TIMEOUT_RC names for
# its last argument (`path=rc,path=rc`), else 0. No test actually runs.
LOGGING_TIMEOUT = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_TIMEOUT_LOG"
for last in "$@"; do :; done
for pair in $(printf '%s' "${FAKE_TIMEOUT_RC:-}" | tr ',' ' '); do
	if [ "${pair%%=*}" = "$last" ]; then exit "${pair#*=}"; fi
done
exit 0
"""
UNIT_MAIN_TEST = "tests/test_unit_main.py"
OWN_MAIN_TEST = "tests/test_own_main.py"
UNITTEST_MAIN_ONLY = ("import unittest\n\n\nclass T(unittest.TestCase):\n\tdef test_ok(self):\n\t\tself.assertTrue(True)\n\n\n"
	"if __name__ == \"__main__\":\n\tunittest.main()\n")
OWN_MAIN = "import sys\n\n\ndef main():\n\treturn 0\n\n\nif __name__ == \"__main__\":\n\tsys.exit(main())\n"


def _logging_timeout(repo: Repo) -> Path:
	stub = repo.bin / "timeout"
	stub.write_text(LOGGING_TIMEOUT, encoding="utf-8")
	stub.chmod(0o755)
	log = repo.tmp / "timeout.log"
	log.write_text("", encoding="utf-8")
	repo.env["FAKE_TIMEOUT_LOG"] = str(log)
	return log


def _xdist_env(repo: Repo, *, present: bool) -> dict[str, str]:
	"""A fake `xdist` package first on PYTHONPATH; absent raises ImportError."""
	root = repo.tmp / ("fake_xdist_present" if present else "fake_xdist_absent")
	(root / "xdist").mkdir(parents=True, exist_ok=True)
	(root / "xdist" / "__init__.py").write_text("" if present else "raise ImportError('no xdist')\n", encoding="utf-8")
	inherited = os.environ.get("PYTHONPATH", "")
	return {"PYTHONPATH": f"{root}{os.pathsep}{inherited}" if inherited else str(root), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": ""}


def _script_files(repo: Repo) -> None:
	(repo.root / UNIT_MAIN_TEST).write_text(UNITTEST_MAIN_ONLY, encoding="utf-8")
	(repo.root / OWN_MAIN_TEST).write_text(OWN_MAIN, encoding="utf-8")
	(repo.root / ".github" / "workflows" / "ci.yml").write_text(
		"jobs:\n  x:\n    steps:\n      - run: PYTHONDONTWRITEBYTECODE=1 python3 tests/test_ci_job_split_contract.py\n"
		f"      - run: PYTHONDONTWRITEBYTECODE=1 python3 {UNIT_MAIN_TEST}\n"
		f"      - run: PYTHONDONTWRITEBYTECODE=1 python3 {OWN_MAIN_TEST}\n", encoding="utf-8")


def _calls(log: Path) -> list[str]:
	"""Each logged command without its leading `<seconds>s` argument."""
	calls = []
	for line in log.read_text(encoding="utf-8").splitlines():
		seconds, _, command = line.partition(" ")
		assert re.fullmatch(r"\d+s", seconds), line
		calls.append(command)
	return calls


XDIST_CALL = re.compile(r"^python3 -m pytest -q -p no:cacheprovider -n 4 --basetemp=(/tmp/md[A-Za-z0-9]{6}) (\S+)$")


def test_shard_leg_runs_each_pytest_file_on_four_workers(repo: Repo) -> None:
	log = _logging_timeout(repo)
	# Leg 0 of 2 holds positions 0 and 2: two pytest files.
	tests = json.dumps(["tests/test_a.py", "tests/test_orchestrate_poll_process.py", "tests/test_b.py", "tests/test_review_merge_train.py"])
	shard = {"CI_MAIN_DELTA_SHARD_INDEX": "0", "CI_MAIN_DELTA_SHARD_COUNT": "2", "CI_MAIN_DELTA_SHARD_TESTS_JSON": tests}
	proc, outputs = repo.run("run-shard", **shard, **_xdist_env(repo, present=True))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {}
	calls = _calls(log)
	matches = [XDIST_CALL.match(call) for call in calls]
	assert all(matches), calls
	assert [match.group(2) for match in matches] == ["tests/test_a.py", "tests/test_b.py"]
	basetemps = {match.group(1) for match in matches}
	assert len(basetemps) == 1
	assert not Path(basetemps.pop()).exists()
	assert "shard_xdist_missing" not in proc.stdout and "shard_basetemp_failed" not in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)
	# A timeout still names the file whose call returned 124.
	log.write_text("", encoding="utf-8")
	proc, outputs = repo.run("run-shard", **shard, **_xdist_env(repo, present=True), FAKE_TIMEOUT_LOG=str(log), FAKE_TIMEOUT_RC="tests/test_b.py=124")
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert outputs == {}
	assert [XDIST_CALL.match(call).group(2) for call in _calls(log)] == ["tests/test_a.py", "tests/test_b.py"]
	lines = [line for line in proc.stdout.splitlines() if line.startswith("CI_MAIN_DELTA ")]
	assert lines[-2] == "CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_timed_out_file path=tests/test_b.py"
	assert "outcome=fail reason=shard_timed_out " in lines[-1]
	assert not any(Path(match.group(1)).exists() for match in map(XDIST_CALL.match, _calls(log)))


def test_shard_leg_runs_unittest_main_only_script_through_pytest(repo: Repo) -> None:
	log = _logging_timeout(repo)
	_script_files(repo)
	# Leg 0 of 2: positions 0 and 2, both files ci.yml runs as scripts.
	tests = json.dumps([UNIT_MAIN_TEST, "tests/test_a.py", OWN_MAIN_TEST, "tests/test_b.py"])
	shard = {"CI_MAIN_DELTA_SHARD_INDEX": "0", "CI_MAIN_DELTA_SHARD_COUNT": "2", "CI_MAIN_DELTA_SHARD_TESTS_JSON": tests}
	xdist = _xdist_env(repo, present=True)
	proc, _outputs = repo.run("run-shard", **shard, **xdist, FAKE_TIMEOUT_LOG=str(log))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	calls = _calls(log)
	assert calls[0] == f"python3 {OWN_MAIN_TEST}", calls
	assert XDIST_CALL.match(calls[1]) and XDIST_CALL.match(calls[1]).group(2) == UNIT_MAIN_TEST, calls
	assert len(calls) == 2
	assert "outcome=start reason=selected script=1 pytest=1 shell=0 shard=0/2" in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)
	# A failure in either fails the leg; nothing collected fails a moved file.
	for rc_spec in (f"{UNIT_MAIN_TEST}=1", f"{OWN_MAIN_TEST}=1", f"{UNIT_MAIN_TEST}=5"):
		log.write_text("", encoding="utf-8")
		proc, outputs = repo.run("run-shard", **shard, **xdist, FAKE_TIMEOUT_LOG=str(log), FAKE_TIMEOUT_RC=rc_spec)
		assert proc.returncode == 1, rc_spec + proc.stdout + proc.stderr
		assert outputs == {}
		assert "outcome=fail reason=tests_failed" in _terminal(proc), rc_spec
	# A plain pytest file that collects nothing still passes, as before.
	log.write_text("", encoding="utf-8")
	proc, _outputs = repo.run("run-shard", **{**shard, "CI_MAIN_DELTA_SHARD_INDEX": "1"}, **xdist, FAKE_TIMEOUT_LOG=str(log),
		FAKE_TIMEOUT_RC="tests/test_a.py=5")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "outcome=ok reason=tests_passed" in _terminal(proc)


def _main_only_rc(repo: Repo, body: str, name: str = "test_fixture.py") -> int:
	(repo.root / "tests" / name).write_text(body, encoding="utf-8")
	proc = subprocess.run(["bash", "-c", 'source scripts/ci_main_delta.sh && ci_main_delta_unittest_main_only "$1"', "_", f"tests/{name}"],
		cwd=repo.root, env=repo.env, capture_output=True, text=True, timeout=60)
	assert proc.stdout == "", proc.stdout
	return proc.returncode


@pytest.mark.parametrize(
	("body", "expected"),
	[
		(UNITTEST_MAIN_ONLY, 0),
		("import unittest\nif __name__ == '__main__':  # run\n\n\t# all of them\n\tunittest.main()  # done\n\n", 0),
		("import unittest\nif __name__ == '__main__':\n\tunittest.main(verbosity=2)\n", 1),
		("import unittest\nif __name__ == '__main__':\n\tprint('x')\n\tunittest.main()\n", 1),
		("import unittest\nif __name__ == '__main__':\n\tunittest.main()\nprint('after')\n", 1),
		("import unittest\ndef load_tests(loader, tests, pattern):\n\treturn tests\nif __name__ == '__main__':\n\tunittest.main()\n", 1),
		("import unittest\nif __name__ == '__main__':\n\tunittest.main()\nif __name__ == '__main__':\n\tunittest.main()\n", 1),
		("from unittest import main\nif __name__ == '__main__':\n\tmain()\n", 1),
		(OWN_MAIN, 1),
		(PASSING_TEST, 1),
	],
)
def test_unittest_main_only_detection(repo: Repo, body: str, expected: int) -> None:
	assert _main_only_rc(repo, body) == expected


def test_unittest_main_only_needs_a_test_file_name(repo: Repo) -> None:
	assert _main_only_rc(repo, UNITTEST_MAIN_ONLY, name="helper_main.py") == 1


def test_unittest_main_only_accepts_the_poll_sharding_test() -> None:
	proc = subprocess.run(["bash", "-c", 'source scripts/ci_main_delta.sh && ci_main_delta_unittest_main_only "$1"', "_",
		"tests/test_ci_poll_test_sharding.py"], cwd=REPO_ROOT, env=_clean_env_minimal(), capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("disable_autoload", [False, True])
def test_shard_leg_without_xdist_runs_as_before(repo: Repo, disable_autoload: bool) -> None:
	log = _logging_timeout(repo)
	_script_files(repo)
	# Leg 0 of 2: positions 0, 2 and 4.
	tests = json.dumps([UNIT_MAIN_TEST, "tests/test_b.py", "tests/test_a.py", "tests/test_orchestrate_poll_process.py", OWN_MAIN_TEST])
	xdist = _xdist_env(repo, present=disable_autoload)
	if disable_autoload:
		xdist["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="0", CI_MAIN_DELTA_SHARD_COUNT="2", CI_MAIN_DELTA_SHARD_TESTS_JSON=tests,
		**xdist, FAKE_TIMEOUT_LOG=str(log))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {}
	assert _calls(log) == [f"python3 {UNIT_MAIN_TEST}", f"python3 {OWN_MAIN_TEST}", "python3 -m pytest -q -p no:cacheprovider tests/test_a.py"]
	assert proc.stdout.count("CI_MAIN_DELTA mode=run_tests outcome=note reason=shard_xdist_missing\n") == 1
	assert "outcome=start reason=selected script=2 pytest=1 shell=0 shard=0/2" in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)


def test_non_shard_run_tests_never_uses_xdist(repo: Repo) -> None:
	log = _logging_timeout(repo)
	_script_files(repo)
	repo.tests_file.write_text(f"tests/test_a.py\ntests/test_b.py\n{UNIT_MAIN_TEST}\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests", **_xdist_env(repo, present=True), FAKE_TIMEOUT_LOG=str(log))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "false"}
	assert _calls(log) == [f"python3 {UNIT_MAIN_TEST}", "python3 -m pytest -q -p no:cacheprovider tests/test_a.py tests/test_b.py"]
	assert "shard_xdist" not in proc.stdout and "shard_basetemp" not in proc.stdout
	assert "outcome=start reason=selected script=1 pytest=2 shell=0" in proc.stdout


# --- run-tests ----------------------------------------------------------------


def test_run_tests_pass(repo: Repo) -> None:
	repo.tests_file.write_text("tests/test_a.py\ntests/test_ci_job_split_contract.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "false"}
	assert "structure ok" in proc.stdout
	assert "CI_MAIN_DELTA mode=run_tests outcome=start reason=selected script=1 pytest=1 shell=0" in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)
	# Issue #11937: per-file notes belong to shard legs only.
	assert "shard_file_secs" not in proc.stdout


def test_run_tests_failure_fails_the_job(repo: Repo) -> None:
	(repo.root / "tests" / "test_a.py").write_text(FAILING_TEST, encoding="utf-8")
	(repo.root / "tests" / "test_s.sh").write_text("exit 0\n", encoding="utf-8")
	repo.tests_file.write_text("tests/test_a.py\ntests/test_s.sh\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 1
	assert outputs.get("full_required") == "false"
	assert "outcome=fail reason=tests_failed" in _terminal(proc)


def test_run_tests_timeout_runs_the_full_suite(repo: Repo) -> None:
	stub = repo.bin / "timeout"
	stub.write_text("#!/bin/sh\nexit 124\n", encoding="utf-8")
	stub.chmod(0o755)
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert "outcome=full_required reason=tests_timed_out" in _terminal(proc)


def _start_fields(proc: subprocess.CompletedProcess[str]) -> dict[str, str]:
	line = next(line for line in proc.stdout.splitlines() if "outcome=start" in line)
	return dict(field.split("=", 1) for field in line.split()[1:] if "=" in field)


def _ago(seconds: int) -> str:
	return str(int(time.time()) - seconds)


def test_run_tests_window_counts_time_the_job_already_used(repo: Repo) -> None:
	# Run 47600815260: a 5m19s checkout plus the full 600s pushed the job to
	# 15m29s. With the job anchor the window is 840 minus the job time used.
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(330))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "false"}
	fields = _start_fields(proc)
	assert 330 <= int(fields["job_elapsed"]) <= 340
	assert 500 <= int(fields["window"]) <= 510
	assert "outcome=ok reason=tests_passed" in _terminal(proc)


def test_run_tests_with_no_job_time_left_runs_the_full_suite(repo: Repo) -> None:
	repo.tests_file.write_text("tests/test_ci_job_split_contract.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(900))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "true"}
	assert _start_fields(proc)["window"] == "0"
	assert "outcome=full_required reason=tests_timed_out" in _terminal(proc)
	# No test command started.
	assert "structure ok" not in proc.stdout


def test_run_tests_reads_job_age_from_the_runner_worker_ancestor(repo: Repo) -> None:
	repo.ps_stub(PS_RUNNER_WORKER)
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "false"}
	assert proc.stdout.count("job_elapsed=330 window=510") == 1
	assert "job_start_unknown" not in proc.stdout


@pytest.mark.parametrize("ps_body", [PS_FAILING, PS_NO_WORKER])
def test_run_tests_unknown_job_start_keeps_the_step_cap(repo: Repo, ps_body: str) -> None:
	repo.ps_stub(ps_body)
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {"full_required": "false"}
	assert "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_start_unknown" in proc.stdout
	assert "job_elapsed=unknown window=600" in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)


def test_run_tests_env_anchor_wins_over_the_probe(repo: Repo) -> None:
	repo.ps_stub(PS_RUNNER_WORKER)
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(60))
	fields = _start_fields(proc)
	assert 60 <= int(fields["job_elapsed"]) <= 70
	assert fields["window"] == "600"


@pytest.mark.parametrize("budget", ["abc", "10", "5000"])
def test_run_tests_invalid_job_budget_falls_back_to_840(repo: Repo, budget: str) -> None:
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(300), CI_MAIN_DELTA_JOB_BUDGET_SECS=budget)
	assert "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_budget_invalid_default job_budget=840" in proc.stdout
	assert 530 <= int(_start_fields(proc)["window"]) <= 540


def test_run_tests_valid_job_budget_is_used(repo: Repo) -> None:
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(300), CI_MAIN_DELTA_JOB_BUDGET_SECS="600")
	assert "job_budget_invalid_default" not in proc.stdout
	assert 290 <= int(_start_fields(proc)["window"]) <= 300


@pytest.mark.parametrize("epoch", ["x", "future", "old"])
def test_run_tests_invalid_job_start_uses_the_probe(repo: Repo, epoch: str) -> None:
	value = {"x": "x", "future": str(int(time.time()) + 3600), "old": _ago(30000)}[epoch]
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=value)
	assert outputs == {"full_required": "false"}, proc.stdout + proc.stderr
	assert "CI_MAIN_DELTA mode=run_tests outcome=note reason=job_start_invalid" in proc.stdout
	assert "reason=job_start_unknown" in proc.stdout
	assert "job_elapsed=unknown window=600" in proc.stdout


def test_run_tests_small_step_cap_still_wins(repo: Repo) -> None:
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run("run-tests", CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(60), CI_MAIN_DELTA_TEST_TIMEOUT_SECS="120")
	assert _start_fields(proc)["window"] == "120"


def test_run_shard_keeps_the_per_step_deadline(repo: Repo) -> None:
	# A shard timeout fails the leg, so no job anchor: a long-running job
	# must not turn into a red shard.
	repo.ps_stub(PS_RUNNER_WORKER)
	tests = json.dumps(["tests/test_a.py", "tests/test_b.py"])
	proc, outputs = repo.run("run-shard", CI_MAIN_DELTA_SHARD_INDEX="0", CI_MAIN_DELTA_SHARD_COUNT="2",
		CI_MAIN_DELTA_SHARD_TESTS_JSON=tests, CI_MAIN_DELTA_JOB_STARTED_EPOCH=_ago(900))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {}
	start = next(line for line in proc.stdout.splitlines() if "outcome=start" in line)
	assert start.endswith("shard=0/2 job_elapsed=none window=600")
	assert "job_start" not in proc.stdout
	assert "outcome=ok reason=tests_passed" in _terminal(proc)


@pytest.mark.parametrize(("content", "reason"), [(None, "list_missing"), ("tests/../x.py\n", "list_invalid"), ("/etc/passwd.py\n", "list_invalid")])
def test_run_tests_rejects_a_bad_list(repo: Repo, content: str | None, reason: str) -> None:
	if content is not None:
		repo.tests_file.write_text(content, encoding="utf-8")
	proc, outputs = repo.run("run-tests")
	assert proc.returncode == 1
	assert outputs == {}
	assert f"outcome=fail reason={reason}" in _terminal(proc)


def test_usage_error() -> None:
	proc = subprocess.run(["bash", str(SCRIPT), "bogus"], capture_output=True, text=True)
	assert proc.returncode == 2


def test_script_never_runs_selector_argv() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert ".argv" not in text and "static_checks" not in text and "registry_checks" not in text
	assert "set -uo pipefail" in text


# --- ci.yml wiring ------------------------------------------------------------


def _yaml():
	return pytest.importorskip("yaml")


def _ci() -> dict:
	return _yaml().safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))


def test_delta_job_wiring() -> None:
	ci = _ci()
	job = ci["jobs"][DELTA_JOB]
	assert job["if"] == DELTA_IF
	assert job["permissions"] == {"contents": "read", "actions": "read"}
	assert hosted_timeout_minutes(job["timeout-minutes"]) == 20
	assert job["outputs"]["full_required"] == "${{ steps.main_delta_select.outputs.full_required == 'true' || steps.main_delta_run.outputs.full_required == 'true' }}"
	steps = {step.get("name"): step for step in job["steps"]}
	assert job["steps"][0]["name"] == "Checkout repository"
	# Issue #12302: depth 2 for the PR-delta dispatch, the pushed ref's whole
	# history otherwise; never depth 0 (every branch and tag), and a hung
	# download fails after 5 minutes.
	assert job["steps"][0]["with"]["fetch-depth"] == "${{ github.event_name == 'workflow_dispatch' && inputs.pr_number && 2 || 1000000 }}"
	assert job["steps"][0]["timeout-minutes"] == 5
	assert job["steps"][0]["with"]["persist-credentials"] is False
	assert steps["Verify the final-CI merge ref is current"]["run"] == "bash scripts/ci_final_merge_ref_fresh.sh --depth 2"
	for key in ("shard_count", "shard_indexes", "shard_tests"):
		assert job["outputs"][key] == f"${{{{ steps.main_delta_select.outputs.{key} }}}}"
	select = steps["Select the delta tests"]
	assert select["id"] == "main_delta_select"
	assert select["run"] == "bash scripts/ci_main_delta.sh select"
	assert select["env"]["MAIN_PUSH_DELTA_MAX_TEST_FILES"] == "${{ vars.MAIN_PUSH_DELTA_MAX_TEST_FILES || '60' }}"
	assert select["env"]["MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES"] == "${{ vars.MAIN_PUSH_DELTA_SHARD_MAX_TEST_FILES || '240' }}"
	assert select["env"]["MAIN_PUSH_DELTA_SHARD_TEST_FILES"] == "${{ vars.MAIN_PUSH_DELTA_SHARD_TEST_FILES || '30' }}"
	assert select["env"]["CI_MAIN_DELTA_HEAD_SHA"] == "${{ github.sha }}"
	# Issue #10927: the pushed branch on a push (main or orchestrator/project-*).
	assert select["env"]["CI_MAIN_DELTA_BRANCH"] == "${{ github.event_name == 'push' && github.ref_name || 'main' }}"
	assert select["env"]["CI_MAIN_DELTA_PR_MODE"] == "${{ github.event_name == 'workflow_dispatch' && inputs.pr_delta == 'true' }}"
	run = steps["Run the delta tests"]
	assert run["id"] == "main_delta_run"
	assert run["if"] == "steps.main_delta_select.outputs.full_required == 'false' && steps.main_delta_select.outputs.shard_count == '0'"
	assert run["run"] == "bash scripts/ci_main_delta.sh run-tests"


def test_shard_job_wiring() -> None:
	import re
	jobs = _ci()["jobs"]
	job = jobs[SHARDS_JOB]
	assert job["needs"] == DELTA_JOB
	assert job["if"] == SHARDS_IF
	assert hosted_timeout_minutes(job["timeout-minutes"]) == 20
	assert job["permissions"] == {"contents": "read"}
	strategy = job["strategy"]
	assert strategy["fail-fast"] is False
	match = re.search(r"^CI_MAIN_DELTA_MAX_SHARDS=(\d+)$", SCRIPT.read_text(encoding="utf-8"), re.M)
	assert match and strategy["max-parallel"] == int(match.group(1)) == 8
	assert strategy["matrix"] == {"main-delta-shard": "${{ fromJSON(needs.tests-main-delta.outputs.shard_indexes) }}"}
	assert job["steps"][0]["name"] == "Checkout repository"
	assert job["steps"][0]["with"]["persist-credentials"] is False
	step = next(s for s in job["steps"] if s.get("name") == "Run the delta test shard")
	assert step["id"] == "main_delta_shard_run"
	assert step["run"] == "bash scripts/ci_main_delta.sh run-shard"
	assert step["env"] == {
		"CI_MAIN_DELTA_HEAD_SHA": "${{ github.sha }}",
		"CI_MAIN_DELTA_SHARD_INDEX": "${{ matrix.main-delta-shard }}",
		"CI_MAIN_DELTA_SHARD_COUNT": "${{ needs.tests-main-delta.outputs.shard_count }}",
		"CI_MAIN_DELTA_SHARD_TESTS_JSON": "${{ needs.tests-main-delta.outputs.shard_tests }}",
		# Issue #12798: the follow-class live-copy preparation reads the switch.
		# Issue #12798: the follow rule is active only where the hold switch is on.
		"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": "${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}",
		"CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED": "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}",
	}
	# No token or secret reaches the legs, and nothing is expanded into `run:`.
	assert "secrets." not in json.dumps(job) and "github.token" not in json.dumps(job)
	assert all("${{" not in str(s.get("run", "")) for s in job["steps"])
	assert SHARDS_JOB in jobs["lint"]["needs"]
	assert SHARDS_JOB in jobs["budget-watch"]["needs"]


def test_gated_jobs_wait_for_the_delta_job() -> None:
	jobs = _ci()["jobs"]
	for job_id in GATED_JOBS:
		assert jobs[job_id]["needs"] == DELTA_JOB, job_id
		assert jobs[job_id]["if"] == _gated_if(job_id), job_id
	assert DELTA_JOB in jobs["lint"]["needs"]
	assert DELTA_JOB in jobs["budget-watch"]["needs"]


def test_schedule_trigger_and_concurrency() -> None:
	ci = _ci()
	on = ci.get("on", ci.get(True))
	assert on["schedule"] == [{"cron": "30 4,10,16,22 * * *"}]
	group = ci["concurrency"]["group"]
	assert "github.event_name == 'schedule' && format('ci-schedule-{0}', github.ref)" in group
	assert group.index("ci-schedule-") < group.index("format('ci-{0}', github.run_id)")
	# Scheduled runs are never cancelled.
	assert "schedule" not in ci["concurrency"]["cancel-in-progress"]


def test_lint_env_and_status_run_kind() -> None:
	steps = {step.get("name"): step for step in _ci()["jobs"]["lint"]["steps"]}
	env = steps["Require every CI job to succeed"]["env"]
	assert env["CI_MAIN_DELTA_REQUESTED"] == ("${{ (github.event_name == 'push' && github.ref == 'refs/heads/main' && vars.MAIN_PUSH_DELTA_CI_ENABLED != 'false')"
		f" || {INTEGRATION_PUSH_ARM} || {PR_DELTA_DISPATCH} }}}}")
	assert env["CI_MAIN_DELTA_JOB"] == DELTA_JOB
	assert env["CI_MAIN_DELTA_SHARDS_JOB"] == SHARDS_JOB
	run_kind = steps["Report the final CI result as a commit status"]["env"]["CI_FINAL_STATUS_RUN_KIND"]
	# Issue #10927: an integration push run is labelled delta or full too.
	assert "(startsWith(github.ref, 'refs/heads/orchestrator/project-') && github.event_name == 'push')" in run_kind


def test_workflow_text_carries_the_switch_without_yaml() -> None:
	text = CI_WORKFLOW.read_text(encoding="utf-8")
	# Issue #11094: the three owner jobs end with their own owner arm.
	assert text.count("needs.tests-main-delta.outputs.full_required == 'true'))\"") == len(GATED_JOBS) - len(OWNER_JOBS)
	for job_id in OWNER_JOBS.values():
		assert text.count(f"contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',{job_id},')))\"") == 1, job_id
	assert "bash scripts/ci_main_delta.sh select" in text
	assert 'cron: "30 4,10,16,22 * * *"' in text
	# Issue #10927: the integration-branch switch, read as "not false" (default on).
	assert text.count("vars.INTEGRATION_PUSH_DELTA_CI_ENABLED == 'false'") == len(GATED_JOBS)
	assert text.count("vars.INTEGRATION_PUSH_DELTA_CI_ENABLED != 'false'") == 2


# --- lint aggregate -----------------------------------------------------------


def _aggregate(needs: dict, *, delta_requested: str, sync_quick: str = "false", docs_only_verified: str = "false") -> subprocess.CompletedProcess[str]:
	step = next(s for s in _ci()["jobs"]["lint"]["steps"] if s.get("name") == "Require every CI job to succeed")
	env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
	env.update({
		"CI_NEEDS_JSON": json.dumps(needs),
		"CI_DOCS_ONLY_VERIFIED": docs_only_verified,
		"CI_DOCS_ONLY_GATED_JOBS": step["env"]["CI_DOCS_ONLY_GATED_JOBS"],
		"CI_SYNC_QUICK_REQUESTED": sync_quick,
		"CI_SYNC_QUICK_JOB": "tests-sync-quick",
		"CI_MAIN_DELTA_REQUESTED": delta_requested,
		"CI_MAIN_DELTA_JOB": DELTA_JOB,
		"CI_MAIN_DELTA_SHARDS_JOB": SHARDS_JOB,
	})
	return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)


def _needs(gated: str, delta: str, full_required: str | None = "false", *, shard_count: str | None = "0", shards: str = "skipped",
		owner_jobs: str | None = "none", results: dict[str, str] | None = None) -> dict:
	needs = {"static-checks": {"result": "success", "outputs": {}}, "tests-sync-quick": {"result": "skipped", "outputs": {}}}
	for job_id in GATED_JOBS:
		needs[job_id] = {"result": (results or {}).get(job_id, gated), "outputs": {}}
	outputs: dict[str, str] = {}
	if full_required is not None:
		outputs["full_required"] = full_required
		if shard_count is not None:
			outputs["shard_count"] = shard_count
		if owner_jobs is not None:
			outputs["delta_owner_jobs"] = owner_jobs
	needs[DELTA_JOB] = {"result": delta, "outputs": outputs}
	needs[SHARDS_JOB] = {"result": shards, "outputs": {}}
	return needs


@pytest.mark.parametrize(
	("gated", "delta", "full_required", "requested", "passes"),
	[
		# Push to main, delta suite held: the seven skips are accepted.
		("skipped", "success", "false", "true", True),
		# Delta asked for the full suite: the seven must run and pass.
		("skipped", "success", "true", "true", False),
		("success", "success", "true", "true", True),
		("failure", "success", "true", "true", False),
		# Delta failed, or its output is missing.
		("skipped", "failure", "false", "true", False),
		("skipped", "success", None, "true", False),
		("skipped", "success", "", "true", False),
		# Scheduled / stable / project / dispatch runs (not requested): the
		# delta skip is accepted, a skipped test job is not.
		("success", "skipped", "false", "false", True),
		("skipped", "skipped", "false", "false", False),
		# Switch off on a push to main: same as any other run.
		("success", "skipped", None, "false", True),
	],
)
def test_aggregate_matrix(gated: str, delta: str, full_required: str | None, requested: str, passes: bool) -> None:
	proc = _aggregate(_needs(gated, delta, full_required), delta_requested=requested)
	assert (proc.returncode == 0) is passes, proc.stdout + proc.stderr


def test_aggregate_delta_job_failing_is_named() -> None:
	proc = _aggregate(_needs("skipped", "failure"), delta_requested="true")
	assert proc.returncode == 1
	assert DELTA_JOB in proc.stdout


@pytest.mark.parametrize(
	("shard_count", "shards", "full_required", "requested", "passes"),
	[
		# Sharded delta selection: the shard job must succeed.
		("3", "success", "false", "true", True),
		("8", "success", "false", "true", True),
		("3", "failure", "false", "true", False),
		("3", "cancelled", "false", "true", False),
		("3", "skipped", "false", "true", False),
		# A missing or invalid shard_count is never trusted.
		(None, "skipped", "false", "true", False),
		("", "skipped", "false", "true", False),
		("1", "success", "false", "true", False),
		("9", "success", "false", "true", False),
		("x", "success", "false", "true", False),
		# Unsharded selection: the shard job's skip is accepted, a red leg is not.
		("0", "skipped", "false", "true", True),
		("0", "failure", "false", "true", False),
		# Full suite asked for: the gated jobs decide, the shard skip is accepted.
		("", "skipped", "true", "true", True),
		# Not a delta run: the skip is accepted.
		("0", "skipped", "false", "false", True),
	],
)
def test_aggregate_shard_matrix(shard_count: str | None, shards: str, full_required: str, requested: str, passes: bool) -> None:
	gated = "success" if full_required == "true" or requested == "false" else "skipped"
	delta = "skipped" if requested == "false" else "success"
	proc = _aggregate(_needs(gated, delta, full_required, shard_count=shard_count, shards=shards), delta_requested=requested)
	assert (proc.returncode == 0) is passes, proc.stdout + proc.stderr
	if shards in ("failure", "cancelled") or (shard_count == "3" and shards == "skipped"):
		assert SHARDS_JOB in proc.stdout


def test_aggregate_sharded_shard_job_missing_from_needs_fails() -> None:
	needs = _needs("skipped", "success", "false", shard_count="3", shards="success")
	del needs[SHARDS_JOB]
	proc = _aggregate(needs, delta_requested="true")
	assert proc.returncode == 1
	assert SHARDS_JOB in proc.stdout


# --- Worker tests and owner jobs (issue #11094) ------------------------------


NODE_STUB = '''#!/bin/sh
echo "$(basename "$0") $* @ $(basename "$(pwd)")" >> "$FAKE_NODE_LOG"
if [ "$(basename "$0")" = "npx" ] && [ "$(basename "$(pwd)")" = "${FAKE_NPX_FAIL_TOOL:-}" ]; then
	exit 1
fi
exit 0
'''


def _worker_files(repo: Repo, *paths: str) -> None:
	for rel in paths:
		tool_dir = repo.root / "/".join(rel.split("/")[:2])
		(tool_dir / "test").mkdir(parents=True, exist_ok=True)
		(tool_dir / "package.json").write_text("{}\n", encoding="utf-8")
		(repo.root / rel).write_text("// test\n", encoding="utf-8")


def _node_stubs(repo: Repo) -> Path:
	log = repo.tmp / "node.log"
	log.write_text("", encoding="utf-8")
	for name in ("npm", "npx"):
		stub = repo.bin / name
		stub.write_text(NODE_STUB, encoding="utf-8")
		stub.chmod(0o755)
	repo.env["FAKE_NODE_LOG"] = str(log)
	return log


def test_worker_test_selection_runs_in_the_delta_job(repo: Repo) -> None:
	# Runs 48647827175 / 48454691082: the selector returned broker.test.ts for
	# a README change and the whole selection became selection_invalid.
	_worker_files(repo, BROKER_TEST, RELAY_TEST)
	head = repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=f"{BROKER_TEST},{RELAY_TEST},{BROKER_TEST}")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {**UNSHARDED, "worker_tests": "true", "worker_tools": "claude-pool-broker,alert-relay"}
	# The Worker files never reach the pytest list.
	assert repo.listed() == ["tests/test_a.py", "tests/test_ci_job_split_contract.py"]
	assert _terminal(proc) == (f"CI_MAIN_DELTA mode=select outcome=ok reason=selected base={repo.base[:12]} head={head[:12]}"
		" changed=5 tests=1 worker_tests=2 owner_jobs=0")
	assert "CI_MAIN_DELTA_SUMMARY outcome=delta reason=selected" in proc.stdout


def test_deleted_worker_test_is_skipped(repo: Repo) -> None:
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=BROKER_TEST)
	assert outputs == UNSHARDED, proc.stdout
	assert _terminal(proc).endswith(" worker_tests=0 owner_jobs=0")


@pytest.mark.parametrize("path", [
	"tools/unknown/test/x.test.ts",
	"tools/claude-pool-broker/src/index.ts",
	"tools/claude-pool-broker/test/../../../scripts/x.test.ts",
	"tools/claude-pool-broker/test/x.test.js",
	"scripts/x.sh",
])
def test_unknown_tool_test_path_is_still_selection_invalid(repo: Repo, path: str) -> None:
	_worker_files(repo, BROKER_TEST)
	target = repo.root / path
	if ".." not in path:
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text("x\n", encoding="utf-8")
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=f"{BROKER_TEST},{path}")
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=selection_invalid " in _terminal(proc)
	assert "CI_MAIN_DELTA_SUMMARY outcome=full reason=selection_invalid" in proc.stdout


@pytest.mark.parametrize("sharded", sorted(OWNER_JOBS))
def test_sharded_file_routes_to_its_owner_job(repo: Repo, sharded: str) -> None:
	head = repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=sharded)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {**UNSHARDED, "delta_owner_jobs": f",{OWNER_JOBS[sharded]},"}
	assert repo.listed() == ["tests/test_a.py", "tests/test_ci_job_split_contract.py"]
	assert _terminal(proc) == (f"CI_MAIN_DELTA mode=select outcome=ok reason=selected base={repo.base[:12]} head={head[:12]}"
		" changed=1 tests=1 worker_tests=0 owner_jobs=1")
	# Switched off: the full suite, as before.
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=sharded, **SWITCH_OFF)
	assert outputs == {"full_required": "true"}
	assert "reason=sharded_test_selected " in _terminal(proc)
	assert "CI_MAIN_DELTA_SUMMARY outcome=full reason=sharded_test_selected" in proc.stdout


@pytest.mark.parametrize("marker", ["", "false", "1"])
def test_without_the_routing_marker_the_fallbacks_stay(repo: Repo, marker: str) -> None:
	# An older ci.yml (PR-delta final CI runs the head branch's copy) has no
	# Worker step, owner `if:` arms or owner check in lint: full suite.
	_worker_files(repo, BROKER_TEST)
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=BROKER_TEST, CI_MAIN_DELTA_ROUTING_SUPPORTED=marker)
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=selection_invalid " in _terminal(proc)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA="tests/test_orchestrate_poll_process.py", CI_MAIN_DELTA_ROUTING_SUPPORTED=marker)
	assert outputs == {"full_required": "true"}, proc.stdout
	assert "reason=sharded_test_selected " in _terminal(proc)


def test_every_sharded_file_routes_once_per_owner_job(repo: Repo) -> None:
	repo.commit("push", files={"src/a.sh": "echo 1\n"})
	repo.runs(_run(repo.base))
	extra = ",".join([*OWNER_JOBS, "tests/test_review_merge_train.py"])
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=extra)
	assert outputs["delta_owner_jobs"] == ",orchestrate-poll,tests-heal-plan-and-validation,tests-system-python,", proc.stdout
	assert outputs["full_required"] == "false"
	assert "owner_jobs=3" in _terminal(proc)


def test_sharded_selection_also_routes_its_owner_job(repo: Repo) -> None:
	paths = _generated(repo, 90)
	proc, outputs = repo.run("select", FAKE_SELECTOR_EXTRA=",".join([*paths, "tests/test_orchestrate_poll_process.py"]))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs["shard_count"] == "3"
	assert outputs["delta_owner_jobs"] == ",orchestrate-poll,"
	assert "tests/test_orchestrate_poll_process.py" not in json.loads(outputs["shard_tests"])
	assert outputs["full_required"] == "false"
	assert _terminal(proc).endswith(" shards=3 worker_tests=0 owner_jobs=1")
	assert "CI_MAIN_DELTA_SUMMARY outcome=delta reason=selected_sharded" in proc.stdout


def test_summary_line_reaches_the_step_summary(repo: Repo) -> None:
	summary = repo.tmp / "step_summary"
	repo.runs(_run(repo.base))
	_proc, _outputs = repo.run("select", GITHUB_STEP_SUMMARY=str(summary))
	assert summary.read_text(encoding="utf-8") == "CI_MAIN_DELTA_SUMMARY outcome=delta reason=no_changes\n"
	_proc, outputs = repo.run("select", GITHUB_STEP_SUMMARY=str(summary), CI_MAIN_DELTA_HEAD_SHA="f" * 40)
	assert outputs == {"full_required": "true"}
	assert summary.read_text(encoding="utf-8").splitlines()[-1] == "CI_MAIN_DELTA_SUMMARY outcome=full reason=head_mismatch"
	# An unwritable summary never fails the step.
	proc, outputs = repo.run("select", GITHUB_STEP_SUMMARY=str(repo.tmp))
	assert proc.returncode == 0 and outputs["full_required"] == "false"


def test_timeout_fallback_writes_a_full_summary_line(repo: Repo) -> None:
	stub = repo.bin / "timeout"
	stub.write_text("#!/bin/sh\nexit 124\n", encoding="utf-8")
	stub.chmod(0o755)
	repo.tests_file.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, _outputs = repo.run("run-tests")
	assert "CI_MAIN_DELTA_SUMMARY outcome=full reason=tests_timed_out" in proc.stdout


def test_run_worker_tests_runs_each_tool_folder(repo: Repo) -> None:
	_worker_files(repo, BROKER_TEST, RELAY_TEST)
	log = _node_stubs(repo)
	proc, outputs = repo.run("run-worker-tests", CI_MAIN_DELTA_WORKER_TOOLS="claude-pool-broker,alert-relay,claude-pool-broker")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert outputs == {}
	assert log.read_text(encoding="utf-8").splitlines() == [
		"npm ci --no-audit --no-fund @ claude-pool-broker",
		"npx vitest run @ claude-pool-broker",
		"npm ci --no-audit --no-fund @ alert-relay",
		"npx vitest run @ alert-relay",
	]
	assert "CI_MAIN_DELTA mode=run_worker_tests outcome=ok reason=worker_tests_passed " in _terminal(proc)
	assert _terminal(proc).endswith(" tests=2 tools=2")


def test_run_worker_tests_failure_fails_the_step(repo: Repo) -> None:
	_worker_files(repo, BROKER_TEST, RELAY_TEST)
	log = _node_stubs(repo)
	proc, _outputs = repo.run("run-worker-tests", CI_MAIN_DELTA_WORKER_TOOLS="claude-pool-broker,alert-relay", FAKE_NPX_FAIL_TOOL="claude-pool-broker")
	assert proc.returncode == 1
	assert "outcome=fail reason=worker_tests_failed" in _terminal(proc)
	# The other tool still ran.
	assert "npx vitest run @ alert-relay" in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("tools", ["", "none", "unknown", "claude-pool-broker,", "claude-pool-broker;true", "../claude-pool-broker", "alert-relay"])
def test_run_worker_tests_rejects_bad_input(repo: Repo, tools: str) -> None:
	# alert-relay has no package.json in this repo: rejected too.
	_worker_files(repo, BROKER_TEST)
	log = _node_stubs(repo)
	proc, _outputs = repo.run("run-worker-tests", CI_MAIN_DELTA_WORKER_TOOLS=tools)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "CI_MAIN_DELTA mode=run_worker_tests outcome=fail reason=worker_input_invalid " in _terminal(proc)
	assert log.read_text(encoding="utf-8") == ""


def _script_array(name: str) -> list[str]:
	import re
	match = re.search(rf"^{name}=\(\n(.*?)\n\)$", SCRIPT.read_text(encoding="utf-8"), re.M | re.S)
	assert match, name
	return [line.strip().strip('"') for line in match.group(1).splitlines() if line.strip()]


def test_owner_jobs_match_the_script_and_run_their_file() -> None:
	text = CI_WORKFLOW.read_text(encoding="utf-8")
	sharded = _script_array("CI_MAIN_DELTA_SHARDED_TESTS")
	owners = _script_array("CI_MAIN_DELTA_SHARDED_TEST_JOBS")
	assert dict(zip(sharded, owners)) == OWNER_JOBS
	jobs = _ci()["jobs"]
	for path, job_id in OWNER_JOBS.items():
		assert path in json.dumps(jobs[job_id]), (job_id, path)
		assert job_id in jobs["lint"]["needs"]
	assert "MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED" in text


def test_worker_tools_have_a_vitest_step() -> None:
	steps = _ci()["jobs"]["tests-release-and-log-analysis"]["steps"]
	for tool in _script_array("CI_MAIN_DELTA_WORKER_TOOL_ALLOWLIST"):
		step = next(s for s in steps if s.get("working-directory") == f"tools/{tool}")
		assert "npm ci --no-audit --no-fund" in step["run"] and "npx vitest run" in step["run"], tool
		assert (REPO_ROOT / "tools" / tool / "package.json").is_file(), tool


def test_delta_job_worker_and_owner_wiring() -> None:
	job = _ci()["jobs"][DELTA_JOB]
	assert job["outputs"]["worker_tests"] == "${{ steps.main_delta_select.outputs.worker_tests }}"
	assert job["outputs"]["delta_owner_jobs"] == "${{ steps.main_delta_select.outputs.delta_owner_jobs }}"
	names = [step.get("name") for step in job["steps"]]
	steps = {step.get("name"): step for step in job["steps"]}
	select = steps["Select the delta tests"]
	assert select["env"]["MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED"] == "${{ vars.MAIN_PUSH_DELTA_SHARDED_FILES_ENABLED || 'true' }}"
	assert select["env"]["CI_MAIN_DELTA_ROUTING_SUPPORTED"] == "true"
	worker_if = "steps.main_delta_select.outputs.full_required == 'false' && steps.main_delta_select.outputs.worker_tests == 'true'"
	node = steps["Set up Node 22 for the delta Worker tests"]
	assert node["if"] == worker_if
	assert node["uses"].startswith("actions/setup-node@") and node["with"]["node-version"] == "22"
	worker = steps["Run the delta Worker tests (vitest)"]
	assert worker["id"] == "main_delta_worker"
	assert worker["timeout-minutes"] == 8
	assert worker["if"] == worker_if
	assert worker["run"] == "bash scripts/ci_main_delta.sh run-worker-tests"
	assert worker["env"] == {
		"CI_MAIN_DELTA_HEAD_SHA": "${{ github.sha }}",
		"CI_MAIN_DELTA_WORKER_TOOLS": "${{ steps.main_delta_select.outputs.worker_tools }}",
	}
	# Select, then Node, then the Worker tests, then run-tests.
	order = [names.index(n) for n in ("Select the delta tests", "Set up Node 22 for the delta Worker tests",
		"Run the delta Worker tests (vitest)", "Run the delta tests")]
	assert order == sorted(order)
	# Only the select step gets a token.
	for name in ("Set up Node 22 for the delta Worker tests", "Run the delta Worker tests (vitest)"):
		assert "GH_TOKEN" not in steps[name].get("env", {}) and "secrets." not in json.dumps(steps[name])


@pytest.mark.parametrize(
	("owner_jobs", "results", "shard_count", "shards", "passes"),
	[
		# Today's behaviour: no owner job, every gated skip accepted.
		("none", {}, "0", "skipped", True),
		# A listed owner must succeed; the other six may skip.
		(",orchestrate-poll,", {"orchestrate-poll": "success"}, "0", "skipped", True),
		(",orchestrate-poll,", {}, "0", "skipped", False),
		(",orchestrate-poll,", {"orchestrate-poll": "failure"}, "0", "skipped", False),
		(",orchestrate-poll,tests-system-python,", {"orchestrate-poll": "success", "tests-system-python": "success"}, "0", "skipped", True),
		(",orchestrate-poll,tests-system-python,", {"orchestrate-poll": "success"}, "0", "skipped", False),
		# Owner jobs together with delta shards.
		(",tests-heal-plan-and-validation,", {"tests-heal-plan-and-validation": "success"}, "3", "success", True),
		(",tests-heal-plan-and-validation,", {"tests-heal-plan-and-validation": "success"}, "3", "skipped", False),
		# Missing, empty, malformed or unknown values fail closed.
		(None, {}, "0", "skipped", False),
		("", {}, "0", "skipped", False),
		("orchestrate-poll", {"orchestrate-poll": "success"}, "0", "skipped", False),
		(",static-checks,", {}, "0", "skipped", False),
		(",unknown-job,", {}, "0", "skipped", False),
		(",orchestrate-poll,,", {"orchestrate-poll": "success"}, "0", "skipped", False),
	],
)
def test_aggregate_owner_job_matrix(owner_jobs: str | None, results: dict, shard_count: str, shards: str, passes: bool) -> None:
	needs = _needs("skipped", "success", "false", shard_count=shard_count, shards=shards, owner_jobs=owner_jobs, results=results)
	proc = _aggregate(needs, delta_requested="true")
	assert (proc.returncode == 0) is passes, proc.stdout + proc.stderr
	if owner_jobs and owner_jobs.startswith(",orchestrate-poll,") and passes is False and owner_jobs.count(",") == 2:
		assert "orchestrate-poll" in proc.stdout


def test_aggregate_owner_jobs_are_ignored_when_the_full_suite_ran() -> None:
	# full_required=true: every gated job must succeed anyway.
	proc = _aggregate(_needs("success", "success", "true", owner_jobs=None), delta_requested="true")
	assert proc.returncode == 0, proc.stdout + proc.stderr
