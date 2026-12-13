"""forward-merge-stable-to-main.yml must not push past an overlapping merge-lease holder.

Issue #11027: on 2026-12-09 the forward-merge pushed 8a1bfb94 to `main`. It
changed .github/workflows/implement.yml, which lease holder PR #10867 also
changed, so #10867 was updated from `main` again after its full final CI had
gone green, and about 10 PRs queued behind the lease waited another full run.

These tests run the real "Check merge lease before direct push", "Attempt
direct merge into main" and "Fallback — open PR for manual merge" step bodies
against a local origin, with a `gh` stub that serves the lease record.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq required")

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "forward-merge-stable-to-main.yml"
LEASE_STEP = "Check merge lease before direct push"
DIRECT_STEP = "Attempt direct merge into main"
FALLBACK_STEP = "Fallback — open PR for manual merge"
OVERLAP_PATH = ".github/workflows/implement.yml"
LEASE_SHA = "a" * 40
LEASE_TREE = "b" * 40
HOLDER_HEAD = "c" * 40
LOG_RE = re.compile(r"^FORWARD_MERGE_LEASE_CHECK outcome=(push_direct|deferred_to_pr|read_failed|disabled) holders=(\d+) overlap=(\d+) stable=([0-9a-f]{12})$", re.M)

GH_STUB = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["GH_CALL_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps(args) + "\n")
if args[:1] == ["api"]:
	if os.environ.get("GH_STUB_API_FAIL") == "1":
		sys.stderr.write("HTTP 502: Bad Gateway\n")
		sys.exit(1)
	path = args[1]
	if "--jq" in args:
		jq = args[args.index("--jq") + 1]
		out = subprocess.run(["jq", "-r", jq], input=os.environ.get("GH_STUB_PULLS", "[]"), text=True, capture_output=True, check=True)
		sys.stdout.write(out.stdout)
		sys.exit(0)
	if "/git/matching-refs/" in path:
		sys.stdout.write(os.environ.get("GH_STUB_REFS", "[]"))
		sys.exit(0)
	if "/git/commits/" in path:
		sys.stdout.write(os.environ.get("GH_STUB_COMMIT", "{}"))
		sys.exit(0)
	sys.stderr.write("HTTP 404: Not Found\n")
	sys.exit(1)
if args[:2] == ["pr", "create"]:
	print("https://github.com/o/r/pull/9001")
	sys.exit(0)
sys.exit(0)
"""


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV" and not k.startswith("MERGE_LEASE_") and not k.startswith("FORWARD_MERGE_")}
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


def _steps() -> list[dict]:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	return workflow["jobs"]["forward-merge"]["steps"]


def _step(name: str) -> dict:
	for step in _steps():
		if step.get("name") == name:
			return step
	raise AssertionError(f"step {name!r} not found")


def _body(name: str) -> str:
	body = _step(name)["run"]
	assert "${{" not in body, f"{name}: run bodies must read inputs from env:, not template expressions"
	return body


def _write(repo: Path, rel: str, text: str) -> None:
	target = repo / rel
	target.parent.mkdir(parents=True, exist_ok=True)
	target.write_text(text, encoding="utf-8")


def _setup(tmp: Path, *, stable_path: str = OVERLAP_PATH, conflict: bool = False) -> Path:
	origin = tmp / "origin.git"
	subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env=_env(), check=True)
	work = tmp / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	_write(work, "base.txt", "base\n")
	_write(work, OVERLAP_PATH, "name: implement\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "base")
	_git(work, "checkout", "-qb", "stable")
	_write(work, stable_path, "stable fix\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "stable fix")
	_git(work, "checkout", "-q", "main")
	_write(work, stable_path if conflict else "main_only.txt", "main change\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "main change")
	_git(work, "push", "-q", str(origin), "main", "stable")
	checkout = tmp / "checkout"
	subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(checkout)], env=_env(), check=True)
	_git(checkout, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main", "+refs/heads/stable:refs/remotes/origin/stable")
	# The step sources scripts/ from the checkout; point it at this repo's copy.
	(checkout / "scripts").symlink_to(REPO_ROOT / "scripts", target_is_directory=True)
	with (checkout / ".git" / "info" / "exclude").open("a", encoding="utf-8") as fh:
		fh.write("/scripts\n")
	return checkout


def _record(*, pr: int = 10867, paths: list[str] | None = None, expires_in: int = 3600, holders: list[tuple[int, int, list[str]]] | None = None) -> str:
	now = int(time.time())
	lines = ["merge-lease v1", "state=held", f"pr={pr}", f"head={HOLDER_HEAD}", f"expires={now + expires_in}", f"acquired={now - 60}", f"updated={now - 60}"]
	union: list[str] = list(paths or [])
	for holder_pr, holder_exp, holder_paths in holders or []:
		lines.append(f"holder={holder_pr} head={HOLDER_HEAD} expires={now + holder_exp} acquired={now - 60} updated={now - 60}")
	for holder_pr, _exp, holder_paths in holders or []:
		for path in holder_paths:
			lines.append(f"holder_path={holder_pr} {path}")
			union.append(path)
	lines.append("paths:")
	lines.extend(union)
	return "\n".join(lines) + "\n"


def _refs(present: bool = True) -> str:
	if not present:
		return "[]"
	return json.dumps([{"ref": "refs/merge-lease/main", "object": {"sha": LEASE_SHA, "type": "commit"}}])


class Harness:
	def __init__(self, tmp: Path, checkout: Path) -> None:
		self.tmp = tmp
		self.checkout = checkout
		bin_dir = tmp / "bin"
		bin_dir.mkdir()
		gh = bin_dir / "gh"
		gh.write_text(GH_STUB, encoding="utf-8")
		gh.chmod(0o755)
		self.call_log = tmp / "gh_calls.jsonl"
		self.call_log.write_text("", encoding="utf-8")
		self.output = tmp / "github_output"
		self.output.write_text("", encoding="utf-8")
		self.env = _env()
		self.env.update(
			{
				"PATH": f"{bin_dir}:{self.env.get('PATH', '')}",
				"GH_CALL_LOG": str(self.call_log),
				"GH_TOKEN": "x",
				"GH_RETRY_MAX_ATTEMPTS": "1",
				"GITHUB_OUTPUT": str(self.output),
				"GITHUB_REPOSITORY": "o/r",
				"GITHUB_RUN_ID": "200",
				"GITHUB_RUN_ATTEMPT": "1",
				"GITHUB_SHA": _git(checkout, "rev-parse", "origin/main"),
				"TMPDIR": str(tmp),
			}
		)

	def run(self, name: str, **extra: str) -> subprocess.CompletedProcess[str]:
		self.output.write_text("", encoding="utf-8")
		env = dict(self.env)
		env.update(extra)
		return subprocess.run(["bash", "-e", "-c", _body(name)], cwd=self.checkout, env=env, text=True, capture_output=True, timeout=180, check=False)

	def outputs(self) -> dict[str, str]:
		return dict(line.split("=", 1) for line in self.output.read_text(encoding="utf-8").splitlines() if "=" in line)

	def calls(self) -> list[list[str]]:
		return [json.loads(line) for line in self.call_log.read_text(encoding="utf-8").splitlines() if line.strip()]

	def lease_check(self, *, refs: str = "[]", record: str = "", api_fail: bool = False, aware: str | None = None) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
		extra = {
			"GH_STUB_REFS": refs,
			"GH_STUB_COMMIT": json.dumps({"sha": LEASE_SHA, "tree": {"sha": LEASE_TREE}, "message": record}),
			"GH_STUB_API_FAIL": "1" if api_fail else "0",
		}
		if aware is not None:
			extra["FORWARD_MERGE_LEASE_AWARE"] = aware
		proc = self.run(LEASE_STEP, **extra)
		return proc, self.outputs()

	def direct(self, decision: str) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
		proc = self.run(DIRECT_STEP, FORWARD_MERGE_LEASE_DECISION=decision)
		return proc, self.outputs()

	def origin_main(self) -> str:
		return _git(self.checkout, "ls-remote", "origin", "refs/heads/main").split()[0]


def _log(proc: subprocess.CompletedProcess[str]) -> tuple[str, int, int, str]:
	matches = LOG_RE.findall(proc.stdout)
	assert len(matches) == 1, proc.stdout + proc.stderr
	outcome, holders, overlap, tip = matches[0]
	return outcome, int(holders), int(overlap), tip


def _run_case(tmp: Path, *, checkout: Path | None = None, **lease_kwargs) -> tuple[Harness, subprocess.CompletedProcess[str], dict[str, str]]:
	harness = Harness(tmp, checkout or _setup(tmp))
	proc, outputs = harness.lease_check(**lease_kwargs)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	return harness, proc, outputs


def test_overlapping_holder_defers_to_the_fallback_pr() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		harness, proc, outputs = _run_case(tmp, refs=_refs(), record=_record(paths=[OVERLAP_PATH, "README.md"]))
		outcome, holders, overlap, tip = _log(proc)
		assert (outcome, holders, overlap) == ("deferred_to_pr", 1, 1)
		assert tip == _git(harness.checkout, "rev-parse", "origin/stable")[:12]
		assert outputs == {"decision": "deferred_to_pr", "outcome": "deferred_to_pr", "overlap_prs": "10867"}
		assert "::notice::" in proc.stdout and "#10867" in proc.stdout
		before = harness.origin_main()
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "push_rejected"
		assert doutputs.get("lease_deferred") == "true"
		assert harness.origin_main() == before, "the deferred forward-merge must not reach origin main"
		# The merge commit stays on HEAD for the fallback's push_rejected path.
		assert len(_git(harness.checkout, "rev-list", "--parents", "-n1", "HEAD").split()) == 3


def test_path_disjoint_holder_pushes_directly() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		harness, proc, outputs = _run_case(tmp, refs=_refs(), record=_record(paths=["README.md", "scripts/other.sh"]))
		assert _log(proc)[:3] == ("push_direct", 1, 0)
		assert outputs["decision"] == "push_direct" and outputs["overlap_prs"] == ""
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "pushed"
		assert "lease_deferred" not in doutputs
		parents = _git(harness.checkout, "rev-list", "--parents", "-n1", harness.origin_main()).split()
		assert len(parents) == 3


def test_no_lease_ref_pushes_directly() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		harness, proc, outputs = _run_case(Path(td), refs=_refs(present=False))
		assert _log(proc)[:3] == ("push_direct", 0, 0)
		assert outputs["decision"] == "push_direct"
		assert [call[1] for call in harness.calls()] == ["repos/o/r/git/matching-refs/merge-lease/main"]


def test_star_holder_path_defers() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		_harness, proc, outputs = _run_case(Path(td), refs=_refs(), record=_record(paths=["*"]))
		assert _log(proc)[:3] == ("deferred_to_pr", 1, 1)
		assert outputs["decision"] == "deferred_to_pr"


def test_expired_holder_is_ignored() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		_harness, proc, outputs = _run_case(Path(td), refs=_refs(), record=_record(paths=[OVERLAP_PATH], expires_in=-60))
		assert _log(proc)[:3] == ("push_direct", 0, 0)
		assert outputs["decision"] == "push_direct"


def test_multi_holder_record_names_only_the_overlapping_holder() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		record = _record(pr=10867, holders=[(10867, 3600, ["README.md"]), (10981, 3600, [OVERLAP_PATH])])
		_harness, proc, outputs = _run_case(Path(td), refs=_refs(), record=record)
		assert _log(proc)[:3] == ("deferred_to_pr", 2, 1)
		assert outputs["overlap_prs"] == "10981"


def test_lease_read_failure_fails_open_to_a_direct_push() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		harness, proc, outputs = _run_case(Path(td), api_fail=True)
		assert _log(proc)[:3] == ("read_failed", 0, 0)
		assert "::warning::FORWARD_MERGE_LEASE_CHECK lease read failed" in proc.stdout
		assert outputs["decision"] == "push_direct"
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "pushed"


def test_switch_off_restores_the_direct_push_without_api_calls() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		harness, proc, outputs = _run_case(Path(td), refs=_refs(), record=_record(paths=[OVERLAP_PATH]), aware="false")
		assert _log(proc)[:3] == ("disabled", 0, 0)
		assert outputs["decision"] == "push_direct" and outputs["outcome"] == "disabled"
		assert harness.calls() == []
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "pushed"


def test_lease_switch_off_ignores_a_held_record_without_api_calls() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		harness = Harness(Path(td), _setup(Path(td)))
		proc = harness.run(LEASE_STEP, GH_STUB_REFS=_refs(), MERGE_LEASE_ENABLED="false")
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert _log(proc)[:3] == ("disabled", 0, 0)
		assert harness.outputs()["decision"] == "push_direct"
		assert harness.calls() == []


def test_lease_switch_off_without_the_library_logs_disabled() -> None:
	# Only the script is sourced, so _merge_lease_enabled is undefined and the
	# fallback switch parse in forward_merge_lease_decide must give `disabled`.
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		harness = Harness(Path(td), _setup(Path(td)))
		script = 'source scripts/forward_merge_lease_check.sh; declare -F _merge_lease_enabled >/dev/null && exit 9; forward_merge_lease_decide main origin/main origin/stable; echo "decision=${FORWARD_MERGE_LEASE_DECISION}"'
		env = dict(harness.env, MERGE_LEASE_ENABLED="false", GH_STUB_REFS=_refs())
		proc = subprocess.run(["bash", "-c", script], cwd=harness.checkout, env=env, text=True, capture_output=True, timeout=60, check=False)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert _log(proc)[:3] == ("disabled", 0, 0)
		assert "decision=push_direct" in proc.stdout and harness.calls() == []


def test_conflicting_merge_keeps_the_conflict_path() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		checkout = _setup(tmp, conflict=True)
		harness, proc, outputs = _run_case(tmp, checkout=checkout, refs=_refs(), record=_record(paths=[OVERLAP_PATH]))
		# The overlap is still computed for a conflicting merge (the fragment
		# carry can resolve some conflicts and push), but a real conflict
		# takes the conflict path before the deferral check.
		assert _log(proc)[:3] == ("deferred_to_pr", 1, 1)
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "conflict"
		assert "lease_deferred" not in doutputs
		assert OVERLAP_PATH in doutputs.get("conflict_files", "")


FRAGMENT_PATH = "changelog.d/10527-broker-retry.md"
FRAGMENT_CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Older entry.\n\n## [v1.0.0] - 2026-01-01\n\n- Released.\n"


def _setup_fragment_conflict(tmp: Path) -> Path:
	"""stable folds and deletes a fragment main edited (issue #11137) and changes OVERLAP_PATH."""
	origin = tmp / "origin.git"
	subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env=_env(), check=True)
	work = tmp / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	_write(work, "CHANGELOG.md", FRAGMENT_CHANGELOG)
	_write(work, FRAGMENT_PATH, "<!-- changelog: fixed -->\n- **Broker retry.** The first version of this entry.\n")
	_write(work, OVERLAP_PATH, "name: implement\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "base")
	_git(work, "checkout", "-qb", "stable")
	subprocess.run(
		["python3", str(REPO_ROOT / "scripts" / "assemble_changelog.py"), "assemble", "--repo-root", str(work)],
		cwd=work, env=dict(_env(), PYTHONDONTWRITEBYTECODE="1"), check=True, capture_output=True, text=True,
	)
	assert not (work / FRAGMENT_PATH).exists()
	_write(work, OVERLAP_PATH, "stable fix\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "release: fold fragments")
	_git(work, "checkout", "-q", "main")
	_write(work, FRAGMENT_PATH, "<!-- changelog: fixed -->\n- **Broker retry.** The corrected version of this entry.\n")
	_git(work, "add", "-A")
	_git(work, "commit", "-qm", "main: edit fragment")
	_git(work, "push", "-q", str(origin), "main", "stable")
	checkout = tmp / "checkout"
	subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(checkout)], env=_env(), check=True)
	_git(checkout, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main", "+refs/heads/stable:refs/remotes/origin/stable")
	(checkout / "scripts").symlink_to(REPO_ROOT / "scripts", target_is_directory=True)
	with (checkout / ".git" / "info" / "exclude").open("a", encoding="utf-8") as fh:
		fh.write("/scripts\n")
	return checkout


def test_fragment_carry_conflict_still_defers_to_an_overlapping_holder() -> None:
	# Review finding: a merge-tree conflict skipped the overlap check, and the
	# fragment carry then resolved the conflict and pushed past the holder.
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		checkout = _setup_fragment_conflict(tmp)
		harness, proc, outputs = _run_case(tmp, checkout=checkout, refs=_refs(), record=_record(paths=[OVERLAP_PATH]))
		assert _log(proc)[:3] == ("deferred_to_pr", 1, 1)
		assert outputs["decision"] == "deferred_to_pr" and outputs["overlap_prs"] == "10867"
		before = harness.origin_main()
		dproc, doutputs = harness.direct(outputs["decision"])
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert f"FORWARD_MERGE_FRAGMENT_CARRY fragment={FRAGMENT_PATH} outcome=carried" in dproc.stdout
		assert doutputs.get("merge_status") == "push_rejected"
		assert doutputs.get("lease_deferred") == "true"
		assert harness.origin_main() == before, "the deferred forward-merge must not reach origin main"
		assert len(_git(harness.checkout, "rev-list", "--parents", "-n1", "HEAD").split()) == 3


def test_empty_decision_pushes_directly() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		harness = Harness(tmp, _setup(tmp))
		before = harness.origin_main()
		dproc, doutputs = harness.direct("")
		assert dproc.returncode == 0, dproc.stdout + dproc.stderr
		assert doutputs.get("merge_status") == "pushed"
		assert harness.origin_main() != before


def test_missing_script_fails_open() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		tmp = Path(td)
		checkout = _setup(tmp)
		(checkout / "scripts").unlink()
		harness = Harness(tmp, checkout)
		proc, outputs = harness.lease_check()
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert outputs == {"decision": "push_direct"}
		assert "::warning::" in proc.stdout


def _fallback_body(tmp: Path, overlap_prs: str) -> str:
	harness, _proc, outputs = _run_case(tmp, refs=_refs(), record=_record(paths=[OVERLAP_PATH]))
	dproc, doutputs = harness.direct(outputs["decision"])
	assert dproc.returncode == 0, dproc.stdout + dproc.stderr
	fproc = harness.run(
		FALLBACK_STEP,
		GH_STUB_PULLS="[]",
		MERGE_STATUS=doutputs["merge_status"],
		CONFLICT_FILES="",
		LEASE_DEFERRED=doutputs["lease_deferred"],
		LEASE_OVERLAP_PRS=overlap_prs,
	)
	assert fproc.returncode == 0, fproc.stdout + fproc.stderr
	assert harness.outputs().get("reason") == "lease_deferred"
	creates = [call for call in harness.calls() if call[:2] == ["pr", "create"]]
	assert len(creates) == 1, harness.calls()
	return creates[0][creates[0].index("--body") + 1]


def test_deferred_fallback_body_names_the_holder() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		body = _fallback_body(Path(td), "10867,10981")
		assert "could not push directly (deferred: merge-lease holder PR(s) #10867, #10981 change overlapping files" in body
		assert "branch protection" not in body


def test_deferred_fallback_body_drops_non_numeric_prs() -> None:
	with tempfile.TemporaryDirectory(prefix="fwd_merge_lease_") as td:
		body = _fallback_body(Path(td), "10867\n[x](http://evil)")
		assert "could not push directly (deferred: merge-lease holder PR(s) (unknown)" in body
		assert "evil" not in body


def test_workflow_contract() -> None:
	steps = _steps()
	ids = [step.get("id") for step in steps]
	assert ids.index("lease_check") + 1 == ids.index("direct")
	lease = _step(LEASE_STEP)
	assert lease.get("id") == "lease_check"
	assert lease.get("continue-on-error") is True
	assert lease.get("if") == "steps.check.outputs.ahead != '0'"
	assert lease["env"]["FORWARD_MERGE_LEASE_AWARE"] == "${{ vars.FORWARD_MERGE_LEASE_AWARE || 'true' }}"
	assert lease["env"]["MERGE_LEASE_ENABLED"] == "${{ vars.MERGE_LEASE_ENABLED || 'true' }}"
	assert [key for key in lease["env"] if key.startswith("MERGE_LEASE_")] == ["MERGE_LEASE_ENABLED"]
	direct = _step(DIRECT_STEP)
	assert direct["env"]["FORWARD_MERGE_LEASE_DECISION"] == "${{ steps.lease_check.outputs.decision }}"
	# The deferral exits after the conflict branch and before the push loop.
	body = direct["run"]
	assert body.index("merge_status=conflict") < body.index('"deferred_to_pr"') < body.index("git push origin main")
	fallback = _step(FALLBACK_STEP)
	assert fallback["env"]["LEASE_DEFERRED"] == "${{ steps.direct.outputs.lease_deferred }}"
	assert fallback["env"]["LEASE_OVERLAP_PRS"] == "${{ steps.lease_check.outputs.overlap_prs }}"
