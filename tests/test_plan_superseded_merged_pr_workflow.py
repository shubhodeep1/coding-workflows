#!/usr/bin/env python3
"""plan.yml wiring for the superseded CI-repair issue check (issue #7216).

Contract checks read plan.yml as text. Behavioural checks run the step's own
shell body with a fake `gh` on PATH and the real helper staged under
`.codex-workflow-src/scripts`, replaying the #7185 shape: a re-issue (no
labels, pipeline author) of triage issue #6977 for PR #6976, which merged
with CI green on its final head.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLAN_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "plan.yml"
STEP_NAME = "Close superseded CI-repair issue (merged PR)"
REPO = "acme/widgets"
PIPELINE = "pipeline-bot"
HEAD_SHA = "c" * 40
HEAD_BRANCH = "ai/issue-6969"


IMPLEMENT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "implement.yml"
HANDOFF_SUPPORT_REF_STEP = "Resolve workflow support ref for CI-triage PR-not-open hand-off"
HANDOFF_CHECKOUT_STEP = "Checkout support source for CI-triage PR-not-open hand-off"
HANDOFF_STEP = "Hand off CI-triage issue whose PR is no longer open"


def _step_names(workflow: Path = PLAN_WORKFLOW) -> list[str]:
	return [line.strip()[len("- name: "):] for line in workflow.read_text().splitlines()
		if line.startswith("      - name: ")]


def _step_block(name: str, workflow: Path = PLAN_WORKFLOW) -> list[str]:
	lines = workflow.read_text().splitlines()
	start = lines.index(f"      - name: {name}")
	end = next(i for i in range(start + 1, len(lines))
		if lines[i].startswith("      - name: ") or lines[i].startswith("      # "))
	return lines[start:end]


def _step_run(name: str, workflow: Path = PLAN_WORKFLOW) -> str:
	block = _step_block(name, workflow)
	run_at = block.index("        run: |")
	return textwrap.dedent("\n".join(block[run_at + 1:])) + "\n"


def test_step_order_and_gating():
	names = _step_names()
	position = names.index(STEP_NAME)
	assert names.index("Skip stale /answer comments") < position
	assert position < names.index("Check and claim /answer command")
	assert position < names.index("Run Codex planning")
	block = "\n".join(_step_block(STEP_NAME))
	assert "        if: env.SKIP_PLAN != 'true'" in block
	assert "PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED: ${{ vars.PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED || 'true' }}" in block


def test_step_runs_only_the_trusted_helper_without_untrusted_expressions():
	body = _step_run(STEP_NAME)
	assert "${{" not in body
	assert 'python3 -I -B "${helper}" classify' in body
	assert ".codex-workflow-src/scripts/plan_superseded_merged_pr.py" in body
	assert "scripts/plan_superseded_merged_pr.py\"" not in body.replace(".codex-workflow-src/scripts/", "").replace(
		".codex-workflow-src-main/scripts/", "")


def test_ref_context_honours_the_reroute():
	ref_ctx = _step_run("Capture planning ref context")
	assert 'HEAD_BRANCH="${PLAN_REROUTED_REF}"' in ref_ctx
	reroute = ref_ctx.index('if [ -n "${PLAN_REROUTED_REF:-}" ]; then\n  REF_MISMATCH="false"')
	assert reroute > ref_ctx.index('REF_MISMATCH="true"')
	build = _step_run("Build planning context")
	assert "MERGED PULL REQUEST FACTS" in build
	assert "Rerouted from merged PR head to base" in build


def test_workflow_parses_as_yaml():
	yaml = pytest.importorskip("yaml")
	steps = yaml.safe_load(PLAN_WORKFLOW.read_text())["jobs"]["plan"]["steps"]
	step = next(step for step in steps if step.get("name") == STEP_NAME)
	assert step["id"] == "superseded_merged_pr"


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps(args) + "\n")
if args[:2] == ["api", "user"]:
	print(os.environ["FAKE_LOGIN"])
	sys.exit(0)
if args[:2] in (["issue", "edit"], ["issue", "close"]):
	sys.exit(1 if os.environ.get("FAKE_EDIT_FAIL") == "1" else 0)
if args and args[0] == "api":
	path = next(arg for arg in args if arg.startswith("repos/"))
	if path.endswith("/comments") and "-f" in args:
		sys.exit(1 if os.environ.get("FAKE_COMMENT_FAIL") == "1" else 0)
	fixtures = json.load(open(os.environ["GH_FIXTURES"], encoding="utf-8"))
	if path in fixtures:
		print(json.dumps(fixtures[path]))
		sys.exit(0)
	print("HTTP 404: Not Found", file=sys.stderr)
	sys.exit(1)
sys.exit(2)
'''


def _triage_body() -> str:
	return "\n".join([
		"<!-- check-failure-triage:pr=6976 -->",
		"",
		f"- **Pull request:** https://github.com/{REPO}/pull/6976 (`{HEAD_BRANCH}`)",
		"- **Failing check:** `CI` (conclusion: `failure`)",
		f"- **Check details:** https://github.com/{REPO}/actions/runs/123",
		"",
		"---",
	])


def _fixtures(run_conclusion: str, merged: bool = True, base_ref: str = "main") -> dict:
	triage = {"number": 6977, "body": _triage_body(), "user": {"login": "owner-human"},
		"author_association": "OWNER", "labels": [{"name": "ai:check-triage"}]}
	return {
		f"repos/{REPO}/issues/6977": triage,
		f"repos/{REPO}/pulls/6976": {"merged_at": "2026-10-10T00:00:00Z" if merged else None, "state": "closed",
			"merged": merged,
			"head": {"sha": HEAD_SHA, "ref": HEAD_BRANCH, "repo": {"full_name": REPO}}, "base": {"ref": base_ref}},
		f"repos/{REPO}/actions/runs/123": {"workflow_id": 77, "repository": {"full_name": REPO}},
		f"repos/{REPO}/actions/workflows/77/runs?head_sha={HEAD_SHA}&per_page=1":
			{"workflow_runs": [{"status": "completed", "conclusion": run_conclusion}]},
	}


def _run_step(tmp_path: Path, *, run_conclusion="success", comments=None, env_extra=None, stage_helper=True,
	issue_body="Re-issued by the unblock judge from #6977.\n\nSpecification: fix CI.\n\nWhy: red.", cwd=None,
	merged=True, base_ref="main"):
	work = cwd or (tmp_path / "work")
	work.mkdir(exist_ok=True)
	if stage_helper:
		support = work / ".codex-workflow-src" / "scripts"
		support.mkdir(parents=True, exist_ok=True)
		for name in ("plan_superseded_merged_pr.py", "files_touched_scope_guard.py"):
			shutil.copy2(REPO_ROOT / "scripts" / name, support / name)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH)
	gh.chmod(0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	meta = runtime / "issue_meta.json"
	meta.write_text(json.dumps({"number": 7185, "title": "Re-issue of #6977: CI on PR #6976", "body": issue_body,
		"user": {"login": PIPELINE}, "author_association": "NONE", "labels": []}))
	(runtime / "issue_comments.json").write_text(json.dumps(comments or []))
	fixtures = tmp_path / "fixtures.json"
	fixtures.write_text(json.dumps(_fixtures(run_conclusion, merged=merged, base_ref=base_ref)))
	github_env = tmp_path / "github_env"
	github_env.write_text("")
	log = tmp_path / "gh.log"
	env = {
		"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"GH_LOG": str(log), "GH_FIXTURES": str(fixtures), "FAKE_LOGIN": PIPELINE,
		"GITHUB_ENV": str(github_env), "RUNTIME_DIR": str(runtime),
		"ISSUE_META_FILE": str(meta), "ISSUE_COMMENTS_FILE": str(runtime / "issue_comments.json"),
		"ISSUE_NUMBER": "7185", "REPO_SLUG": REPO, "PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED": "true",
		"PLAN_SUPERSEDE_RESOLVED_REF": "main", "PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	proc = subprocess.run(["bash", "-c", _step_run(STEP_NAME)], cwd=str(work), env=env, text=True,
		capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
	return proc, calls, github_env.read_text()


def test_7185_reissue_is_closed_as_superseded(tmp_path):
	proc, calls, github_env = _run_step(tmp_path)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert "SKIP_PLAN=true" in github_env
	posts = [call for call in calls if call[0] == "api" and call[1].endswith("/comments") and "-f" in call]
	assert len(posts) == 1
	body = posts[0][posts[0].index("-f") + 1]
	assert f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->" in body
	assert HEAD_BRANCH not in body
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert "ai:closed" in edit and "ai:planning" in edit and "ai:clarification" in edit
	close = next(call for call in calls if call[:2] == ["issue", "close"])
	assert close[close.index("--reason") + 1] == "not planned"
	assert "outcome=superseded label=applied close=done comment=posted" in output


def test_existing_marker_skips_the_post_but_still_closes(tmp_path):
	marker = f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->"
	comments = [{"user": {"login": PIPELINE}, "body": f"Earlier.\n{marker}"}]
	proc, calls, github_env = _run_step(tmp_path, comments=comments)
	assert proc.returncode == 0, proc.stderr
	assert not [call for call in calls if call[0] == "api" and call[1].endswith("/comments")]
	assert any(call[:2] == ["issue", "close"] for call in calls)
	assert "SKIP_PLAN=true" in github_env


def test_marker_from_another_author_does_not_count(tmp_path):
	marker = f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->"
	comments = [{"user": {"login": "someone"}, "body": marker}]
	proc, calls, _ = _run_step(tmp_path, comments=comments)
	assert any(call[0] == "api" and call[1].endswith("/comments") for call in calls), proc.stdout


def test_comment_failure_plans_as_usual(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, env_extra={"FAKE_COMMENT_FAIL": "1"})
	assert proc.returncode == 0
	assert "SKIP_PLAN" not in github_env
	assert "reason=comment_failed" in proc.stdout
	assert not any(call[:2] == ["issue", "close"] for call in calls)


def test_close_failure_still_skips_planning(tmp_path):
	proc, _, github_env = _run_step(tmp_path, env_extra={"FAKE_EDIT_FAIL": "1"})
	assert proc.returncode == 0
	assert "SKIP_PLAN=true" in github_env
	assert "label=failed close=failed" in proc.stdout


def test_switch_off_makes_no_calls(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, env_extra={"PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED": "False"})
	assert proc.returncode == 0
	assert calls == [] and github_env == ""
	assert "outcome=skip reason=disabled" in proc.stdout


def test_non_candidate_makes_no_calls(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, issue_body="Accepted with this follow-up by the unblock judge (#7185).")
	assert proc.returncode == 0
	assert calls == [] and github_env == ""
	assert "reason=not_candidate" in proc.stdout


def test_missing_helper_plans_as_usual(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, stage_helper=False)
	assert proc.returncode == 0
	assert "SKIP_PLAN" not in github_env
	assert "reason=helper_missing" in proc.stdout
	assert calls == []


def _git(*args, cwd):
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e.invalid", "GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@e.invalid"})
	subprocess.run(["git", *args], cwd=str(cwd), env=env, check=True, capture_output=True)


def test_merged_check_failed_reroutes_to_base(tmp_path):
	origin = tmp_path / "origin.git"
	seed = tmp_path / "seed"
	work = tmp_path / "work"
	_git("init", "-q", "--bare", str(origin), cwd=tmp_path)
	_git("init", "-q", "-b", "main", str(seed), cwd=tmp_path)
	(seed / "README.md").write_text("base\n")
	_git("add", "README.md", cwd=seed)
	_git("commit", "-q", "-m", "base", cwd=seed)
	_git("push", "-q", str(origin), "main", cwd=seed)
	_git("checkout", "-q", "-b", HEAD_BRANCH, cwd=seed)
	(seed / "README.md").write_text("head\n")
	_git("commit", "-q", "-am", "head", cwd=seed)
	_git("push", "-q", str(origin), HEAD_BRANCH, cwd=seed)
	_git("clone", "-q", "-b", HEAD_BRANCH, str(origin), str(work), cwd=tmp_path)
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={"PLAN_SUPERSEDE_RESOLVED_REF": HEAD_BRANCH})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PLAN_REROUTED_REF=main" in github_env
	assert "SKIP_PLAN" not in github_env
	assert (work / "README.md").read_text() == "base\n"
	facts_line = next(line for line in github_env.splitlines() if line.startswith("PLAN_MERGED_PR_FACTS_FILE="))
	facts = Path(facts_line.split("=", 1)[1]).read_text()
	assert "plan against main" in facts and HEAD_BRANCH not in facts
	assert f"outcome=rerouted from={HEAD_BRANCH} to=main" in proc.stdout
	assert not any(call[:2] == ["issue", "close"] for call in calls)


def test_failed_reroute_skips_planning_instead_of_using_the_former_head(tmp_path):
	origin = tmp_path / "origin.git"
	seed = tmp_path / "seed"
	work = tmp_path / "work"
	_git("init", "-q", "--bare", str(origin), cwd=tmp_path)
	_git("init", "-q", "-b", HEAD_BRANCH, str(seed), cwd=tmp_path)
	(seed / "README.md").write_text("head\n")
	_git("add", "README.md", cwd=seed)
	_git("commit", "-q", "-m", "head", cwd=seed)
	# The base branch "main" is absent on origin, so the fetch fails.
	_git("push", "-q", str(origin), HEAD_BRANCH, cwd=seed)
	_git("clone", "-q", "-b", HEAD_BRANCH, str(origin), str(work), cwd=tmp_path)
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={"PLAN_SUPERSEDE_RESOLVED_REF": HEAD_BRANCH})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "PLAN_REROUTED_REF" not in github_env
	assert "outcome=skip reason=reroute_failed" in proc.stdout
	assert not any(call[:2] == ["issue", "close"] for call in calls)


def test_reroute_keeps_staged_support_copies_that_differ_between_head_and_base(tmp_path):
	# "Stage workflow support files" overwrites tracked scripts/ files; a
	# plain checkout refuses when such a file differs between head and base.
	origin = tmp_path / "origin.git"
	seed = tmp_path / "seed"
	work = tmp_path / "work"
	_git("init", "-q", "--bare", str(origin), cwd=tmp_path)
	_git("init", "-q", "-b", "main", str(seed), cwd=tmp_path)
	(seed / "scripts").mkdir()
	(seed / "README.md").write_text("base\n")
	(seed / "scripts" / "helper.sh").write_text("base helper\n")
	_git("add", "README.md", "scripts/helper.sh", cwd=seed)
	_git("commit", "-q", "-m", "base", cwd=seed)
	_git("push", "-q", str(origin), "main", cwd=seed)
	_git("checkout", "-q", "-b", HEAD_BRANCH, cwd=seed)
	(seed / "README.md").write_text("head\n")
	(seed / "scripts" / "helper.sh").write_text("head helper\n")
	_git("commit", "-q", "-am", "head", cwd=seed)
	_git("push", "-q", str(origin), HEAD_BRANCH, cwd=seed)
	_git("clone", "-q", "-b", HEAD_BRANCH, str(origin), str(work), cwd=tmp_path)
	(work / "scripts" / "helper.sh").write_text("staged helper\n")
	proc, _, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={"PLAN_SUPERSEDE_RESOLVED_REF": HEAD_BRANCH})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PLAN_REROUTED_REF=main" in github_env, proc.stdout + proc.stderr
	assert "SKIP_PLAN" not in github_env
	assert (work / "README.md").read_text() == "base\n"
	assert (work / "scripts" / "helper.sh").read_text() == "staged helper\n"


def test_reroute_keeps_ignored_staged_helpers_the_base_tracks(tmp_path):
	# Consumer runs list staged helpers in scripts/.gitignore; checkout
	# overwrites an ignored file when the target commit tracks that path.
	origin = tmp_path / "origin.git"
	seed = tmp_path / "seed"
	work = tmp_path / "work"
	_git("init", "-q", "--bare", str(origin), cwd=tmp_path)
	_git("init", "-q", "-b", "main", str(seed), cwd=tmp_path)
	(seed / "scripts").mkdir()
	(seed / "README.md").write_text("base\n")
	(seed / "scripts" / "helper.sh").write_text("base helper\n")
	_git("add", "README.md", "scripts/helper.sh", cwd=seed)
	_git("commit", "-q", "-m", "base", cwd=seed)
	_git("push", "-q", str(origin), "main", cwd=seed)
	_git("checkout", "-q", "-b", HEAD_BRANCH, cwd=seed)
	_git("rm", "-q", "scripts/helper.sh", cwd=seed)
	(seed / "README.md").write_text("head\n")
	_git("commit", "-q", "-am", "head", cwd=seed)
	_git("push", "-q", str(origin), HEAD_BRANCH, cwd=seed)
	_git("clone", "-q", "-b", HEAD_BRANCH, str(origin), str(work), cwd=tmp_path)
	(work / "scripts").mkdir(exist_ok=True)
	(work / "scripts" / "helper.sh").write_text("staged helper\n")
	(work / "scripts" / ".gitignore").write_text("helper.sh\n.gitignore\n")
	proc, _, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={"PLAN_SUPERSEDE_RESOLVED_REF": HEAD_BRANCH})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PLAN_REROUTED_REF=main" in github_env, proc.stdout + proc.stderr
	assert (work / "README.md").read_text() == "base\n"
	assert (work / "scripts" / "helper.sh").read_text() == "staged helper\n"


# Issue #7477: "Resolve integration ref" now tolerates reason=pr_not_open and
# exports pr_not_open=true; the checkout is then the default branch. The step
# must close the issue, plan on the PR's base, or skip planning.
PR_NOT_OPEN_ENV = {"PLAN_PR_NOT_OPEN": "true", "GITHUB_RUN_ID": "99"}


def _origin_with_branches(tmp_path, default_branch, base_branch=None):
	"""A bare origin holding `default_branch` (and `base_branch` when given),
	plus a work clone checked out on the default branch."""
	origin = tmp_path / "origin.git"
	seed = tmp_path / "seed"
	work = tmp_path / "work"
	_git("init", "-q", "--bare", str(origin), cwd=tmp_path)
	_git("init", "-q", "-b", default_branch, str(seed), cwd=tmp_path)
	(seed / "README.md").write_text("default\n")
	_git("add", "README.md", cwd=seed)
	_git("commit", "-q", "-m", "default", cwd=seed)
	_git("push", "-q", str(origin), default_branch, cwd=seed)
	if base_branch and base_branch != default_branch:
		_git("checkout", "-q", "-b", base_branch, cwd=seed)
		(seed / "README.md").write_text("base\n")
		_git("commit", "-q", "-am", "base", cwd=seed)
		_git("push", "-q", str(origin), base_branch, cwd=seed)
	_git("clone", "-q", "-b", default_branch, str(origin), str(work), cwd=tmp_path)
	return work


def test_pr_not_open_reroutes_to_non_default_base(tmp_path):
	work = _origin_with_branches(tmp_path, "trunk", "main")
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "trunk", "PLAN_SUPERSEDE_RESOLVED_REF": "trunk"})
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert "PLAN_REROUTED_REF=main" in github_env, output
	assert "SKIP_PLAN" not in github_env
	assert (work / "README.md").read_text() == "base\n"
	assert f"outcome=rerouted from={HEAD_BRANCH} to=main" in proc.stdout
	assert not any(call[:2] == ["issue", "close"] for call in calls)


def test_pr_not_open_plans_on_default_base(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure",
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main", "PLAN_SUPERSEDE_RESOLVED_REF": "main"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN" not in github_env
	assert "PLAN_REROUTED_REF" not in github_env
	assert "outcome=plan reason=merged_check_not_passed" in proc.stdout
	assert "gate=none gate_rc=not_run" in proc.stdout
	assert not any(call[:2] == ["issue", "close"] for call in calls)


# Stand-in for scripts/check_triage_resolution.py: records its argv and prints
# the verdict the test asks for, so the wiring is tested without the gate's
# own API reads (tests/test_check_triage_resolution.py covers those).
STUB_TRIAGE_GATE = r'''import json, os, sys
with open(os.environ["STUB_GATE_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("STUB_GATE_STDERR"):
	sys.stderr.write(os.environ["STUB_GATE_STDERR"] + "\n")
if os.environ.get("STUB_GATE_STATUS") != "__crash__":
	print(json.dumps({"status": os.environ.get("STUB_GATE_STATUS", ""), "issue": 7185}))
sys.exit(int(os.environ.get("STUB_GATE_RC", "0")))
'''


def _run_with_stub_gate(tmp_path, status, rc="0", stderr=""):
	work = tmp_path / "work"
	(work / ".codex-workflow-src" / "scripts").mkdir(parents=True)
	(work / ".codex-workflow-src" / "scripts" / "check_triage_resolution.py").write_text(STUB_TRIAGE_GATE, encoding="utf-8")
	gate_log = tmp_path / "gate.log"
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main", "PLAN_SUPERSEDE_RESOLVED_REF": "main",
			"STUB_GATE_LOG": str(gate_log), "STUB_GATE_STATUS": status, "STUB_GATE_RC": rc,
			"STUB_GATE_STDERR": stderr})
	gate_calls = [json.loads(line) for line in gate_log.read_text().splitlines()] if gate_log.exists() else []
	return proc, calls, github_env, gate_calls


@pytest.mark.parametrize("status", ["resolved", "already_resolved"])
def test_merged_red_head_green_default_branch_skips_planning(tmp_path, status):
	# Consumer fun-token-multi-chain #765: the PR merged with the check red on
	# its final head, main ran it green afterwards, and planning still ran.
	proc, calls, github_env, gate_calls = _run_with_stub_gate(tmp_path, status)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert f"outcome=resolved reason=default_branch_green gate={status}" in proc.stdout
	assert len(gate_calls) == 1
	args = gate_calls[0]
	assert args[0] == "gate"
	assert args[args.index("--repo") + 1] == REPO and args[args.index("--issue-number") + 1] == "7185"
	assert args[args.index("--default-branch") + 1] == "main"
	assert "--dry-run" not in args
	# The gate itself writes the evidence comment and the close.
	assert not any(call[:2] == ["issue", "close"] for call in calls)
	# The step drops the ai:planning label this job added.
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert edit[edit.index("--remove-label") + 1] == "ai:planning"
	assert f"gate={status} gate_rc=0 label=applied" in proc.stdout


def test_merged_red_head_green_label_failure_is_reported(tmp_path):
	work = tmp_path / "work"
	(work / ".codex-workflow-src" / "scripts").mkdir(parents=True)
	(work / ".codex-workflow-src" / "scripts" / "check_triage_resolution.py").write_text(STUB_TRIAGE_GATE, encoding="utf-8")
	proc, _, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main", "PLAN_SUPERSEDE_RESOLVED_REF": "main",
			"STUB_GATE_LOG": str(tmp_path / "gate.log"), "STUB_GATE_STATUS": "resolved", "STUB_GATE_RC": "0",
			"FAKE_EDIT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "outcome=resolved reason=default_branch_green gate=resolved gate_rc=0 label=failed" in proc.stdout
	assert "::warning::Check-triage issue #7185 was closed but ai:planning could not be removed." in proc.stdout + proc.stderr


def test_merged_red_head_unverified_gate_still_plans(tmp_path):
	proc, _, github_env, gate_calls = _run_with_stub_gate(tmp_path, "unverified")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN" not in github_env
	assert "outcome=plan reason=merged_check_not_passed gate=unverified gate_rc=0" in proc.stdout
	assert len(gate_calls) == 1


def test_merged_red_head_gate_close_failure_skips_planning(tmp_path):
	proc, _, github_env, _ = _run_with_stub_gate(tmp_path, "write_failed", rc="3")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "outcome=skip reason=resolved_close_failed gate=write_failed gate_rc=3" in proc.stdout


def test_merged_red_head_gate_error_plans(tmp_path):
	proc, _, github_env, _ = _run_with_stub_gate(tmp_path, "resolved", rc="1")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN" not in github_env
	assert "outcome=plan reason=merged_check_not_passed gate=resolved gate_rc=1" in proc.stdout
	# No stderr from the gate: the warning is still printed.
	assert "::warning::Check-triage resolution gate exited 1" in proc.stdout + proc.stderr


def test_merged_red_head_gate_crash_plans_and_keeps_stderr(tmp_path):
	proc, _, github_env, _ = _run_with_stub_gate(tmp_path, "__crash__", rc="1",
		stderr="CHECK_TRIAGE_RESOLVED issue=7185 outcome=error reason=api_failed ::set-output")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN" not in github_env
	assert "outcome=plan reason=merged_check_not_passed gate=none gate_rc=1" in proc.stdout
	out = proc.stdout + proc.stderr
	assert "::warning::Check-triage resolution gate exited 1" in out
	assert "| CHECK_TRIAGE_RESOLVED issue=7185 outcome=error reason=api_failed : :set-output" in out


def test_step_passes_the_resolution_gate_switch():
	block = "\n".join(_step_block(STEP_NAME))
	assert "CHECK_TRIAGE_RESOLVED_GATE_ENABLED: ${{ vars.CHECK_TRIAGE_RESOLVED_GATE_ENABLED || 'true' }}" in block


def _assert_plan_blocked_handoff(calls, pr="6976"):
	# Issue #7995: the skip must move the issue off ai:planning, or stall
	# recovery re-posts /answer every hour and planning skips forever.
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert edit[edit.index("--add-label") + 1] == "ai:blocked"
	assert edit[edit.index("--remove-label") + 1] == "ai:planning"
	assert not any(call[:2] == ["issue", "close"] for call in calls)
	posts = [call for call in calls if call[0] == "api" and call[1].endswith("/comments") and "-f" in call]
	assert len(posts) == 1
	body = posts[0][posts[0].index("-f") + 1]
	assert body.rstrip().endswith(f"<!-- ai:plan-pr-not-open:v1 pr={pr} run=99 -->")


def test_pr_not_open_closed_unmerged_skips_planning(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, merged=False,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main"})
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert "SKIP_PLAN=true" in github_env
	assert "outcome=skip reason=pr_not_open_unresolved detail=pr_closed_unmerged pr=6976 label=applied comment=posted" in proc.stdout
	assert output.count("::warning::") == 1, output
	_assert_plan_blocked_handoff(calls)


def test_pr_not_open_handoff_label_failure_posts_no_comment(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, merged=False,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main", "FAKE_EDIT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "label=failed comment=skipped" in proc.stdout
	assert not [call for call in calls if call[0] == "api" and call[1].endswith("/comments") and "-f" in call]


def test_pr_not_open_handoff_comment_failure_is_logged(tmp_path):
	# The label landed but the marker comment failed: the log must say so.
	proc, calls, github_env = _run_step(tmp_path, merged=False,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main", "FAKE_COMMENT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "label=applied comment=failed" in proc.stdout
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert edit[edit.index("--add-label") + 1] == "ai:blocked"


def test_pr_not_open_handoff_uses_the_resolver_pr_before_the_classifier(tmp_path):
	# "disabled" exits before the classifier runs, so only the ref step's PR is known.
	proc, calls, _ = _run_step(tmp_path, env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main",
		"PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED": "off", "PLAN_PR_NOT_OPEN_PR": "6976"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "detail=disabled pr=6976" in proc.stdout
	_assert_plan_blocked_handoff(calls)


def test_closed_unmerged_without_pr_not_open_still_plans(tmp_path):
	proc, _, github_env = _run_step(tmp_path, merged=False)
	assert proc.returncode == 0
	assert "SKIP_PLAN" not in github_env
	assert "outcome=plan reason=pr_closed_unmerged" in proc.stdout


@pytest.mark.parametrize("variant,detail", [
	("helper_missing", "helper_missing"),
	("comment_failed", "comment_failed"),
	("disabled", "disabled"),
	("not_candidate", "not_candidate"),
])
def test_pr_not_open_unverifiable_skips_planning(tmp_path, variant, detail):
	env_extra = {**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main"}
	kwargs = {}
	if variant == "helper_missing":
		kwargs["stage_helper"] = False
	elif variant == "comment_failed":
		env_extra["FAKE_COMMENT_FAIL"] = "1"
	elif variant == "disabled":
		env_extra["PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED"] = "False"
	elif variant == "not_candidate":
		kwargs["issue_body"] = "Plain issue body."
	proc, calls, github_env = _run_step(tmp_path, env_extra=env_extra, **kwargs)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert "SKIP_PLAN=true" in github_env
	assert f"outcome=skip reason=pr_not_open_unresolved detail={detail}" in proc.stdout
	assert output.count("::warning::") == 1, output
	assert not any(call[:2] == ["issue", "close"] for call in calls)
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert edit[edit.index("--add-label") + 1] == "ai:blocked"


def test_pr_not_open_failed_reroute_skips(tmp_path):
	# The base branch "main" is absent on origin, so the fetch fails.
	work = _origin_with_branches(tmp_path, "trunk")
	proc, calls, github_env = _run_step(tmp_path, run_conclusion="failure", cwd=work,
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "trunk", "PLAN_SUPERSEDE_RESOLVED_REF": "trunk"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "PLAN_REROUTED_REF" not in github_env
	assert "outcome=skip reason=pr_not_open_unresolved detail=reroute_failed" in proc.stdout
	_assert_plan_blocked_handoff(calls)


def test_pr_not_open_invalid_base_ref_skips(tmp_path):
	proc, _, github_env = _run_step(tmp_path, run_conclusion="failure", base_ref="bad..ref",
		env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "PLAN_REROUTED_REF" not in github_env
	# classify() rejects "bad..ref" itself (_valid_branch) as pr_read_failed,
	# so the shell's invalid_base_ref branch stays defence in depth here.
	assert "reason=pr_not_open_unresolved detail=pr_read_failed" in proc.stdout


def test_superseded_still_closes_on_pr_not_open_path(tmp_path):
	proc, calls, github_env = _run_step(tmp_path, env_extra={**PR_NOT_OPEN_ENV, "PLAN_DEFAULT_BRANCH": "main"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "SKIP_PLAN=true" in github_env
	assert "outcome=superseded" in proc.stdout
	assert "pr_not_open_unresolved" not in proc.stdout
	assert any(call[:2] == ["issue", "close"] for call in calls)


# Issue #7540: implement.yml's "Resolve integration ref" skips on a CI-triage
# PR that is no longer open; the hand-off step closes the issue as superseded
# or labels it ai:blocked, from the verified support copy only.


def test_implement_handoff_steps_order_and_gating():
	names = _step_names(IMPLEMENT_WORKFLOW)
	refctx = names.index("Resolve integration ref")
	ordered = [names.index(n) for n in (HANDOFF_SUPPORT_REF_STEP, HANDOFF_CHECKOUT_STEP, HANDOFF_STEP)]
	assert refctx < ordered[0] < ordered[1] < ordered[2] < names.index("Resolve checkout ref")
	for name in (HANDOFF_SUPPORT_REF_STEP, HANDOFF_CHECKOUT_STEP, HANDOFF_STEP):
		block = "\n".join(_step_block(name, IMPLEMENT_WORKFLOW))
		assert "        if: steps.refctx.outputs.pr_not_open == 'true'" in block
	checkout = "\n".join(_step_block(HANDOFF_CHECKOUT_STEP, IMPLEMENT_WORKFLOW))
	assert "persist-credentials: false" in checkout and "sparse-checkout: scripts" in checkout
	assert "path: .codex-workflow-src" in checkout


def test_implement_handoff_uses_only_the_trusted_helper():
	# The support-ref step inlines github.repository / github.sha like its
	# siblings (test_workflow_support_ref_follows_pin.py); the hand-off body
	# itself takes every value through env:.
	assert "${{" not in _step_run(HANDOFF_STEP, IMPLEMENT_WORKFLOW)
	checkout = "\n".join(_step_block(HANDOFF_CHECKOUT_STEP, IMPLEMENT_WORKFLOW))
	assert "ref: ${{ env.PR_NOT_OPEN_SCRIPT_REF }}" in checkout
	body = _step_run(HANDOFF_STEP, IMPLEMENT_WORKFLOW)
	assert 'python3 -I -B "${helper}" classify' in body
	assert 'sup="$(pwd)/.codex-workflow-src/scripts"' in body
	assert "source scripts/" not in body and "bash scripts/" not in body
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP" not in body
	assert "git checkout" not in body


def test_implement_workflow_parses_with_handoff_step():
	yaml = pytest.importorskip("yaml")
	steps = yaml.safe_load(IMPLEMENT_WORKFLOW.read_text())["jobs"]["implement"]["steps"]
	step = next(step for step in steps if step.get("name") == HANDOFF_STEP)
	assert step["id"] == "pr_not_open_handoff"


def _run_handoff(tmp_path: Path, *, run_conclusion="success", merged=True, comments_fixture=None,
	env_extra=None, stage_helper=True):
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	if stage_helper:
		support = work / ".codex-workflow-src" / "scripts"
		support.mkdir(parents=True, exist_ok=True)
		for name in ("plan_superseded_merged_pr.py", "files_touched_scope_guard.py"):
			shutil.copy2(REPO_ROOT / "scripts" / name, support / name)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH)
	gh.chmod(0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	meta = runtime / "issue_meta.json"
	meta.write_text(json.dumps({"number": 7185, "title": "Re-issue of #6977: CI on PR #6976",
		"body": "Re-issued by the unblock judge from #6977.\n\nSpecification: fix CI.",
		"user": {"login": PIPELINE}, "author_association": "NONE", "labels": []}))
	fixtures_data = _fixtures(run_conclusion, merged=merged)
	if comments_fixture is not None:
		fixtures_data[f"repos/{REPO}/issues/7185/comments?per_page=100"] = comments_fixture
	fixtures = tmp_path / "fixtures.json"
	fixtures.write_text(json.dumps(fixtures_data))
	log = tmp_path / "gh.log"
	env = {
		"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"GH_LOG": str(log), "GH_FIXTURES": str(fixtures), "FAKE_LOGIN": PIPELINE,
		"RUNTIME_DIR": str(runtime), "ISSUE_META_FILE": str(meta),
		"ISSUE_NUMBER": "7185", "REPO_SLUG": REPO, "HANDOFF_PR": "6976", "GITHUB_RUN_ID": "99",
		"PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED": "true", "PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	proc = subprocess.run(["bash", "-c", _step_run(HANDOFF_STEP, IMPLEMENT_WORKFLOW)], cwd=str(work), env=env,
		text=True, capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
	return proc, calls


def _posted_bodies(calls):
	return [call[call.index("-f") + 1] for call in calls
		if call[0] == "api" and call[1].endswith("/comments") and "-f" in call]


def test_implement_handoff_closes_superseded_issue(tmp_path):
	proc, calls = _run_handoff(tmp_path)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->" in bodies[0]
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert "ai:closed" in edit and "ai:awaiting-approval" in edit
	assert edit[edit.index("--add-label") + 1] == "ai:closed"
	close = next(call for call in calls if call[:2] == ["issue", "close"])
	assert close[close.index("--reason") + 1] == "not planned"
	assert "gate=ci_triage_pr_not_open reason=superseded outcome=closed label=applied close=done comment=posted" in proc.stdout


def test_implement_handoff_existing_marker_is_not_posted_again(tmp_path):
	marker = f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->"
	pages = [[{"user": {"login": PIPELINE}, "body": f"Earlier.\n{marker}"}]]
	proc, calls = _run_handoff(tmp_path, comments_fixture=pages)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _posted_bodies(calls) == []
	assert any(call[:2] == ["issue", "close"] for call in calls)
	assert "comment=present" in proc.stdout


def _assert_blocked(proc, calls, detail):
	assert proc.returncode == 0, proc.stdout + proc.stderr
	edit = next(call for call in calls if call[:2] == ["issue", "edit"])
	assert edit[edit.index("--add-label") + 1] == "ai:blocked"
	assert edit[edit.index("--remove-label") + 1] == "ai:awaiting-approval"
	assert not any(call[:2] == ["issue", "close"] for call in calls)
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert bodies[0].rstrip().endswith("<!-- ai:implement-pr-not-open:v1 pr=6976 run=99 -->")
	assert f"reason=blocked_handoff detail={detail} outcome=handed_off" in proc.stdout


def test_implement_handoff_closed_unmerged_is_blocked(tmp_path):
	proc, calls = _run_handoff(tmp_path, merged=False)
	_assert_blocked(proc, calls, "pr_closed_unmerged")


def test_implement_handoff_merged_with_failed_check_is_blocked(tmp_path):
	proc, calls = _run_handoff(tmp_path, run_conclusion="failure")
	_assert_blocked(proc, calls, "merged_check_not_passed")


def test_implement_handoff_missing_helper_is_blocked(tmp_path):
	proc, calls = _run_handoff(tmp_path, stage_helper=False)
	_assert_blocked(proc, calls, "helper_missing")
	assert not any(call[:2] == ["api", "user"] for call in calls)


def test_implement_handoff_switch_off_is_blocked_without_classifier_reads(tmp_path):
	proc, calls = _run_handoff(tmp_path, env_extra={"PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED": "OFF"})
	_assert_blocked(proc, calls, "disabled")
	assert not any(call[0] == "api" and "pulls" in call[1] for call in calls)


def test_implement_handoff_edit_failure_still_exits_zero(tmp_path):
	proc, calls = _run_handoff(tmp_path, merged=False, env_extra={"FAKE_EDIT_FAIL": "1"})
	assert proc.returncode == 0
	assert "label=failed comment=skipped" in proc.stdout
	assert "::warning::" in proc.stdout + proc.stderr
	# No hand-off comment while the label is missing, so a retry cannot duplicate it.
	assert _posted_bodies(calls) == []


# ---------------------------------------------------------------------------
# Issue #11134: "Close answered not-planned decision" (after the planner).

NP_STEP = "Close answered not-planned decision"
NP_FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps(args) + "\n")
if args[:2] == ["api", "user"]:
	print(os.environ["FAKE_LOGIN"])
	sys.exit(0)
if args[:2] == ["issue", "edit"]:
	if os.environ.get("FAKE_SWAP_FAIL") == "1" and "--remove-label" in args:
		sys.exit(1)
	if os.environ.get("FAKE_CLOSED_ADD_FAIL") == "1" and "ai:closed" in args:
		sys.exit(1)
	sys.exit(1 if os.environ.get("FAKE_EDIT_FAIL") == "1" else 0)
if args[:2] == ["issue", "close"]:
	sys.exit(1 if os.environ.get("FAKE_CLOSE_FAIL") == "1" else 0)
if args and args[0] == "api" and "--paginate" in args:
	if os.environ.get("FAKE_REFRESH_FAIL") == "1":
		sys.exit(1)
	with open(os.environ["FAKE_FRESH_COMMENTS"], encoding="utf-8") as handle:
		sys.stdout.write(handle.read())
	sys.exit(0)
if args and args[0] == "api":
	sys.exit(1 if os.environ.get("FAKE_COMMENT_FAIL") == "1" else 0)
if args[:2] == ["label", "create"]:
	sys.exit(0)
sys.exit(2)
'''
NP_QUESTIONS_BODY = "\n".join([
	"**Q1:** Should this issue re-deliver Phase 5a?",
	"- **A** — Keep the decision. Build nothing here and close this issue as not planned (RECOMMENDED)",
	"- **B** — Re-deliver Phase 5a",
	"",
	"<!-- ai:clarification-questions -->",
])
NP_ANSWER_BODY = "/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: A\n"
NP_PLAN_OUTPUT = "\n".join([
	"PLAN_OUTCOME: not_planned question=Q1 option=A reason=Phase 5 superseded by an owner decision",
	"PLAN_SELF_CHECK: BLOCKER: answered decision is to build nothing; close as not planned",
	"STATUS: NOT_CLEAR",
])
NP_MARKER = "<!-- ai:plan-not-planned:v1 question=Q1 option=A -->"


def _np_comments(extra=None) -> list[dict]:
	comments = [
		{"id": 1, "body": NP_QUESTIONS_BODY, "created_at": "2026-12-10T10:00:00Z", "user": {"login": PIPELINE},
			"author_association": "OWNER"},
		{"id": 2, "body": NP_ANSWER_BODY, "created_at": "2026-12-10T11:00:00Z", "user": {"login": PIPELINE},
			"author_association": "OWNER", "html_url": f"https://github.com/{REPO}/issues/6428#issuecomment-2"},
	]
	return comments + (extra or [])


def _run_np_step(tmp_path: Path, *, output=NP_PLAN_OUTPUT, comments=None, env_extra=None, stage_helper=True,
	fresh_comments=None):
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	if stage_helper:
		support = work / ".codex-workflow-src" / "scripts"
		support.mkdir(parents=True, exist_ok=True)
		for name in ("plan_superseded_merged_pr.py", "files_touched_scope_guard.py", "auto_decisions.py"):
			shutil.copy2(REPO_ROOT / "scripts" / name, support / name)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(NP_FAKE_GH)
	gh.chmod(0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	meta = runtime / "issue_meta.json"
	meta.write_text(json.dumps({"number": 6428, "state": "open", "body": "Phase 5a",
		"user": {"login": PIPELINE}, "labels": [{"name": "ai:planning"}]}))
	(runtime / "issue_comments.json").write_text(json.dumps(_np_comments() if comments is None else comments))
	# The step re-reads the thread before closing; by default nothing changed.
	fresh = runtime / "fresh_comments.json"
	fresh.write_text(json.dumps(fresh_comments) if fresh_comments is not None
		else (runtime / "issue_comments.json").read_text())
	parse_file = runtime / "codex_output_parse.txt"
	parse_file.write_text(output)
	github_output = tmp_path / "github_output"
	github_output.write_text("")
	log = tmp_path / "gh.log"
	env = {
		"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"GH_LOG": str(log), "FAKE_LOGIN": PIPELINE, "FAKE_FRESH_COMMENTS": str(fresh),
		"GITHUB_OUTPUT": str(github_output), "RUNTIME_DIR": str(runtime),
		"ISSUE_META_FILE": str(meta), "ISSUE_COMMENTS_FILE": str(runtime / "issue_comments.json"),
		"CODEX_OUTPUT_PARSE_FILE": str(parse_file),
		"ISSUE_NUMBER": "6428", "REPO_SLUG": REPO, "PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED": "true",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	proc = subprocess.run(["bash", "-c", _step_run(NP_STEP)], cwd=str(work), env=env, text=True,
		capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
	return proc, calls, github_output.read_text()


def _np_writes(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] in (["issue", "edit"], ["issue", "close"])
		or (call[0] == "api" and "-f" in call)]


def test_not_planned_step_order_and_gating():
	names = _step_names()
	position = names.index(NP_STEP)
	assert names.index("Fetch issue comments") < names.index("Delete clarification question comments")
	assert names.index("Fetch issue comments") < position
	assert names.index("Parse planning output") < position
	assert names.index("Verify nothing-to-implement block") < position < names.index("Handle blocked planning output")
	block = "\n".join(_step_block(NP_STEP))
	assert ("        if: env.SKIP_PLAN != 'true' && steps.parse_plan.outputs.blocked == 'true' && "
		"steps.parse_plan.outputs.waiting != 'true' && steps.nothing_to_implement_verify.outputs.outcome != 'closed'") in block
	assert "        id: not_planned_decision" in block
	assert "        continue-on-error: true" in block
	assert "PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED: ${{ vars.PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED || 'true' }}" in block
	handler = "\n".join(_step_block("Handle blocked planning output"))
	assert "steps.not_planned_decision.outputs.outcome != 'closed'" in handler
	assert "PLAN_NOT_PLANNED_DECISION_NOTE: ${{ steps.not_planned_decision.outputs.note }}" in handler
	assert 'printf \'%s\\n\' "${PLAN_NOT_PLANNED_DECISION_NOTE}"' in handler


def test_not_planned_step_runs_only_the_trusted_helper():
	body = _step_run(NP_STEP)
	assert "${{" not in body
	assert 'python3 -I -B "${helper}" not-planned' in body
	assert ".codex-workflow-src/scripts/plan_superseded_merged_pr.py" in body
	assert "scripts/plan_superseded_merged_pr.py\"" not in body.replace(".codex-workflow-src/scripts/", "").replace(
		".codex-workflow-src-main/scripts/", "")


def test_not_planned_step_closes_in_order(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	writes = _np_writes(calls)
	# The thread is re-read once before any write.
	refresh = [index for index, call in enumerate(calls) if call[0] == "api" and "--paginate" in call]
	assert len(refresh) == 1 and refresh[0] < calls.index(writes[0])
	assert writes[0][:2] == ["issue", "edit"] and "ai:not-planned-decision" in writes[0] and "ai:closed" not in writes[0]
	assert writes[1][:2] == ["issue", "close"] and writes[1][writes[1].index("--reason") + 1] == "not planned"
	assert writes[2][:2] == ["issue", "edit"] and "ai:closed" in writes[2]
	for label in ("ai:planning", "ai:clarification", "ai:awaiting-approval", "ai:blocked", "ai:waiting-on-dependency"):
		assert label in writes[2]
	# The "Closed as not planned" comment goes last, after the close.
	assert writes[3][0] == "api" and writes[3][1].endswith("/issues/6428/comments")
	body = writes[3][writes[3].index("-f") + 1]
	assert body.rstrip().endswith(NP_MARKER)
	assert len(writes) == 4
	assert "outcome=closed" in github_output.splitlines()
	assert ("PLAN_SUPERSEDED_MERGED_PR issue=6428 question=Q1 option=A source=auto outcome=not_planned "
		"label=applied close=done comment=posted") in output


def test_not_planned_step_existing_marker_skips_the_post(tmp_path):
	existing = {"id": 3, "body": "done\n" + NP_MARKER, "created_at": "2026-12-10T12:00:00Z", "user": {"login": PIPELINE},
		"author_association": "OWNER"}
	proc, calls, github_output = _run_np_step(tmp_path, comments=_np_comments([existing]))
	output = proc.stdout + proc.stderr
	assert not [call for call in calls if call[0] == "api" and "-f" in call]
	assert "comment=present" in output
	assert "outcome=closed" in github_output.splitlines()


def test_not_planned_step_switch_off_or_no_marker_makes_no_writes(tmp_path):
	for case, kwargs in (
		("off", {"env_extra": {"PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED": "false"}}),
		("no_marker", {"output": "BLOCKED: something else\nSTATUS: NOT_CLEAR"}),
	):
		run_dir = tmp_path / case
		run_dir.mkdir()
		proc, calls, github_output = _run_np_step(run_dir, **kwargs)
		assert proc.returncode == 0, case
		assert calls == [], case
		assert "outcome=skipped" in github_output.splitlines(), case
		assert "outcome=closed" not in github_output, case


def test_not_planned_step_guard_refusal_writes_a_note(tmp_path):
	answer = dict(_np_comments()[1], body="/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: B\n")
	proc, calls, github_output = _run_np_step(tmp_path, comments=[_np_comments()[0], answer])
	assert proc.returncode == 0
	assert _np_writes(calls) == []
	lines = github_output.splitlines()
	assert "outcome=skipped" in lines
	assert "note=Not-planned close skipped: pick_mismatch" in lines
	assert "outcome=plan reason=pick_mismatch" in proc.stdout


def test_not_planned_step_close_failure_is_failed(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, env_extra={"FAKE_CLOSE_FAIL": "1"})
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	lines = github_output.splitlines()
	assert "outcome=failed" in lines and "outcome=closed" not in lines
	assert "label=applied close=failed" in output
	# No ai:closed swap after a failed close.
	assert not [call for call in calls if call[:2] == ["issue", "edit"] and "ai:closed" in call]


def test_not_planned_step_label_failure_closes_nothing(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, env_extra={"FAKE_EDIT_FAIL": "1"})
	assert "outcome=failed" in github_output.splitlines()
	assert not [call for call in calls if call[:2] == ["issue", "close"]]
	assert "label=failed close=skipped" in proc.stdout + proc.stderr


def test_not_planned_step_without_helper_plans_as_usual(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, stage_helper=False)
	assert proc.returncode == 0
	assert calls == []
	assert "note=Not-planned close skipped: helper_missing" in github_output.splitlines()


def test_not_planned_step_newer_answer_closes_nothing(tmp_path):
	# Review of #11134: a newer /answer posted while planning ran wins.
	newer = {"id": 9, "body": "/answer Q1: B", "created_at": "2026-12-10T12:00:00Z", "user": {"login": "maintainer"},
		"author_association": "MEMBER"}
	proc, calls, github_output = _run_np_step(tmp_path, fresh_comments=_np_comments([newer]))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _np_writes(calls) == []
	assert "note=Not-planned close skipped: answer_superseded" in github_output.splitlines()


def test_not_planned_step_edited_answer_closes_nothing(tmp_path):
	# Review of #11134: an edit keeps the comment id, so the body digest decides.
	comments = _np_comments()
	comments[1] = dict(comments[1], body=NP_ANSWER_BODY.replace("Q1: A", "Q1: B"))
	proc, calls, github_output = _run_np_step(tmp_path, fresh_comments=comments)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _np_writes(calls) == []
	assert "note=Not-planned close skipped: answer_superseded" in github_output.splitlines()


def test_not_planned_step_failed_writes_log_comment_skipped(tmp_path):
	# No marker comment exists and none is posted, so the log must not say present.
	for case, env_extra in (("label", {"FAKE_EDIT_FAIL": "1"}), ("close", {"FAKE_CLOSE_FAIL": "1"})):
		run_dir = tmp_path / case
		run_dir.mkdir()
		proc, _calls, _github_output = _run_np_step(run_dir, env_extra=env_extra)
		output = proc.stdout + proc.stderr
		assert "comment=skipped" in output, (case, output)
		assert "comment=present" not in output, (case, output)


def test_not_planned_step_refresh_failure_closes_nothing(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, env_extra={"FAKE_REFRESH_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _np_writes(calls) == []
	assert "note=Not-planned close skipped: comments_refresh_failed" in github_output.splitlines()


def test_not_planned_step_swap_failure_retries_the_closed_label(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, env_extra={"FAKE_SWAP_FAIL": "1"})
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert ["issue", "edit", "6428", "--repo", REPO, "--add-label", "ai:closed"] in calls
	assert "closed_label=applied" in output
	assert "outcome=closed" in github_output.splitlines()


def test_not_planned_step_closed_label_failure_still_reports_closed_and_warns(tmp_path):
	proc, calls, github_output = _run_np_step(tmp_path, env_extra={"FAKE_CLOSED_ADD_FAIL": "1"})
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	# The issue is closed, so the blocked handler must not post on it.
	assert "outcome=closed" in github_output.splitlines()
	assert "closed_label=failed" in output
	assert "::warning::" in output


def test_not_planned_step_failed_close_posts_no_closed_comment(tmp_path):
	proc, calls, _github_output = _run_np_step(tmp_path, env_extra={"FAKE_CLOSE_FAIL": "1"})
	assert proc.returncode == 0
	assert not [call for call in calls if call[0] == "api" and "-f" in call]


# ---------------------------------------------------------------------------
# Issue #11636: "Re-file heal decision outside heal scope" (after the
# not-planned step, when it refused with option_not_no_work).

HR_STEP = "Re-file heal decision outside heal scope"
HR_FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps(args) + "\n")
if args[:2] == ["api", "user"]:
	print(os.environ["FAKE_LOGIN"])
	sys.exit(0)
if args[:2] == ["issue", "edit"]:
	sys.exit(1 if os.environ.get("FAKE_EDIT_FAIL") == "1" else 0)
if args[:2] == ["issue", "close"]:
	sys.exit(1 if os.environ.get("FAKE_CLOSE_FAIL") == "1" else 0)
if args and args[0] == "api" and "--paginate" in args:
	with open(os.environ["FAKE_FRESH_COMMENTS"], encoding="utf-8") as handle:
		sys.stdout.write(handle.read())
	sys.exit(0)
if args and args[0] == "api" and "search/issues" in args:
	if os.environ.get("FAKE_SEARCH_FAIL") == "1":
		sys.exit(1)
	with open(os.environ["FAKE_SEARCH"], encoding="utf-8") as handle:
		sys.stdout.write(handle.read())
	sys.exit(0)
if args[:2] == ["api", "repos/" + os.environ["REPO_SLUG"] + "/issues"]:
	if os.environ.get("FAKE_CREATE_FAIL") == "1":
		sys.exit(1)
	for index, arg in enumerate(args):
		if arg.startswith("body=@"):
			with open(arg[len("body=@"):], encoding="utf-8") as src, open(os.environ["FAKE_CREATED_BODY"], "w", encoding="utf-8") as dst:
				dst.write(src.read())
	print("11700")
	sys.exit(0)
if args and args[0] == "api":
	sys.exit(1 if os.environ.get("FAKE_COMMENT_FAIL") == "1" else 0)
if args[:2] == ["label", "create"]:
	sys.exit(0)
sys.exit(2)
'''
HR_QUESTIONS_BODY = "\n".join([
	"**Q1:** Where does the fix for this heal go?",
	"- **A** — Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py` (RECOMMENDED)",
	"- **B** — Implement the fix in this issue",
	"",
	"<!-- ai:clarification-questions -->",
])
HR_ANSWER_BODY = (
	"/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: A\n\nRATIONALE:\n"
	"Q1: The cause is in `.github/workflows/bar.yml`, outside the heal scope.\n"
)
HR_PLAN_OUTPUT = "\n".join([
	"PLAN_OUTCOME: not_planned question=Q1 option=A reason=the fix lies outside the heal scope",
	"STATUS: NOT_CLEAR",
])
HR_HEAL_BODY = "\n".join([
	"<!-- workflow-failure-heal:source=acme/widgets#11600 -->",
	"",
	"## Automated workflow failure heal (generation 1 of max 3)",
	"",
	"intro",
	"",
	"---",
	"",
	"The plan step crashed in bar.yml.",
	"",
	"---",
])
HR_ISSUE_MARKER = "<!-- ai:heal-refile:v1 source=11633 -->"


def _hr_comments(extra=None, *, answer_author=PIPELINE, answer_association="OWNER") -> list[dict]:
	comments = [
		{"id": 1, "body": HR_QUESTIONS_BODY, "created_at": "2026-12-10T10:00:00Z", "user": {"login": PIPELINE},
			"author_association": "OWNER"},
		{"id": 2, "body": HR_ANSWER_BODY, "created_at": "2026-12-10T11:00:00Z", "user": {"login": answer_author},
			"author_association": answer_association, "html_url": f"https://github.com/{REPO}/issues/11633#issuecomment-2"},
	]
	return comments + (extra or [])


def _run_hr_step(tmp_path: Path, *, comments=None, fresh_comments=None, labels=("ai:workflow-heal", "ai:engine-claude"),
	search=None, env_extra=None, heal_body=HR_HEAL_BODY):
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	support = work / ".codex-workflow-src" / "scripts"
	support.mkdir(parents=True, exist_ok=True)
	for name in ("plan_superseded_merged_pr.py", "files_touched_scope_guard.py", "auto_decisions.py"):
		shutil.copy2(REPO_ROOT / "scripts" / name, support / name)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(HR_FAKE_GH)
	gh.chmod(0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	meta = runtime / "issue_meta.json"
	meta.write_text(json.dumps({"number": 11633, "state": "open", "title": "Heal: plan step crashed",
		"body": heal_body, "user": {"login": PIPELINE}, "labels": [{"name": name} for name in labels]}))
	thread = _hr_comments() if comments is None else comments
	(runtime / "issue_comments.json").write_text(json.dumps(thread))
	fresh = runtime / "fresh_comments.json"
	fresh.write_text(json.dumps(thread if fresh_comments is None else fresh_comments))
	search_file = runtime / "search.json"
	search_file.write_text(json.dumps({"items": search or []}))
	parse_file = runtime / "codex_output_parse.txt"
	parse_file.write_text(HR_PLAN_OUTPUT)
	github_output = tmp_path / "github_output"
	github_output.write_text("")
	log = tmp_path / "gh.log"
	created_body = tmp_path / "created_body.md"
	env = {
		"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"GH_LOG": str(log), "FAKE_LOGIN": PIPELINE, "FAKE_FRESH_COMMENTS": str(fresh),
		"FAKE_SEARCH": str(search_file), "FAKE_CREATED_BODY": str(created_body),
		"GITHUB_OUTPUT": str(github_output), "RUNTIME_DIR": str(runtime),
		"ISSUE_META_FILE": str(meta), "ISSUE_COMMENTS_FILE": str(runtime / "issue_comments.json"),
		"CODEX_OUTPUT_PARSE_FILE": str(parse_file),
		"ISSUE_NUMBER": "11633", "REPO_SLUG": REPO, "HEAL_REFILE_ENABLED": "true",
		"HEAL_REFILE_PIPELINE_LOGIN": PIPELINE, "PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	proc = subprocess.run(["bash", "-c", _step_run(HR_STEP)], cwd=str(work), env=env, text=True,
		capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
	created = created_body.read_text() if created_body.exists() else ""
	return proc, calls, github_output.read_text(), created


def _hr_writes(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] in (["issue", "edit"], ["issue", "close"])
		or (call[0] == "api" and ("-f" in call or "-F" in call) and "search/issues" not in call)]


def _hr_is_create(call: list[str]) -> bool:
	return call[:2] == ["api", f"repos/{REPO}/issues"]


def test_heal_refile_step_order_and_gating():
	names = _step_names()
	assert names.index(NP_STEP) < names.index(HR_STEP) < names.index("Handle blocked planning output")
	block = "\n".join(_step_block(HR_STEP))
	assert "        id: heal_refile" in block
	assert "        continue-on-error: true" in block
	assert ("        if: env.SKIP_PLAN != 'true' && steps.parse_plan.outputs.blocked == 'true' && "
		"steps.parse_plan.outputs.waiting != 'true' && steps.nothing_to_implement_verify.outputs.outcome != 'closed' && "
		"steps.not_planned_decision.outputs.reason == 'option_not_no_work'") in block
	assert "HEAL_REFILE_ENABLED: ${{ vars.HEAL_REFILE_ENABLED || 'true' }}" in block
	assert "HEAL_REFILE_PIPELINE_LOGIN: ${{ steps.not_planned_decision.outputs.pipeline_login }}" in block
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in block
	body = _step_run(HR_STEP)
	assert "${{" not in body
	assert 'python3 -I -B "${helper}" heal-refile' in body
	assert ".codex-workflow-src/scripts/plan_superseded_merged_pr.py" in body
	np_body = _step_run(NP_STEP)
	assert 'out "reason=$1"' in np_body
	assert 'out "pipeline_login=${login}"' in np_body
	handler = "\n".join(_step_block("Handle blocked planning output"))
	assert "steps.heal_refile.outputs.outcome != 'closed'" in handler
	assert "HEAL_REFILE_NOTE: ${{ steps.heal_refile.outputs.note }}" in handler
	assert 'printf \'%s\\n\' "${HEAL_REFILE_NOTE}"' in handler


def test_not_planned_step_exports_reason_and_pipeline_login(tmp_path):
	answer = dict(_np_comments()[1], body="/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: B\n")
	proc, _calls, github_output = _run_np_step(tmp_path, comments=[_np_comments()[0], answer])
	assert proc.returncode == 0
	lines = github_output.splitlines()
	assert "reason=pick_mismatch" in lines
	assert f"pipeline_login={PIPELINE}" in lines


def test_heal_refile_step_files_once_and_closes(tmp_path):
	proc, calls, github_output, created = _run_hr_step(tmp_path)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	writes = _hr_writes(calls)
	assert _hr_is_create(writes[0])
	assert "labels[]=ai:engine-claude" in writes[0]
	assert writes[1][:2] == ["issue", "edit"] and "ai:not-planned-decision" in writes[1] and "ai:closed" not in writes[1]
	assert writes[2][:2] == ["issue", "close"] and writes[2][writes[2].index("--reason") + 1] == "not planned"
	assert writes[3][:2] == ["issue", "edit"] and "ai:closed" in writes[3] and "ai:blocked" in writes[3]
	assert writes[4][0] == "api" and writes[4][1].endswith("/issues/11633/comments")
	comment = writes[4][writes[4].index("-f") + 1]
	assert comment.startswith("body=Re-filed as #11700:")
	assert comment.rstrip().endswith("<!-- ai:heal-refile:v1 source=11633 new=11700 -->")
	assert len(writes) == 5
	# The search for an earlier re-file runs once, before the create.
	searches = [index for index, call in enumerate(calls) if "search/issues" in call]
	assert len(searches) == 1 and searches[0] < calls.index(writes[0])
	assert created.rstrip().splitlines()[-1] == HR_ISSUE_MARKER
	assert "\n- Source issue: #11633\n" in created
	assert "  - .github/workflows/bar.yml\n  - scripts/foo.py\n" in created
	lines = github_output.splitlines()
	assert "outcome=closed" in lines and "new_issue=11700" in lines
	assert "HEAL_REFILE issue=11633 new=11700 outcome=filed reason=-" in output


def test_heal_refile_step_rerun_finds_marker_and_files_nothing(tmp_path):
	# A pipeline-login marker comment: no search, no create, no second comment.
	marker = {"id": 3, "body": "Re-filed as #11700.\n\n<!-- ai:heal-refile:v1 source=11633 new=11700 -->",
		"created_at": "2026-12-10T12:00:00Z", "user": {"login": PIPELINE}, "author_association": "OWNER"}
	run_dir = tmp_path / "comment"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hr_step(run_dir, comments=_hr_comments([marker]))
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert not [call for call in calls if "search/issues" in call or _hr_is_create(call)]
	assert not [call for call in calls if call[0] == "api" and "-f" in call]
	assert "outcome=closed" in github_output.splitlines()
	assert "HEAL_REFILE issue=11633 new=11700 outcome=exists reason=-" in output
	# A search hit by the pipeline login with the exact marker line: no create.
	hit = {"number": 11701, "user": {"login": PIPELINE}, "body": "x\n- Source issue: #11633\n\n" + HR_ISSUE_MARKER}
	run_dir = tmp_path / "search"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hr_step(run_dir, search=[hit])
	output = proc.stdout + proc.stderr
	assert not [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11701" in github_output.splitlines()
	assert "HEAL_REFILE issue=11633 new=11701 outcome=exists reason=-" in output
	# A marker comment or search hit from another account does not count.
	forged_comment = dict(marker, user={"login": "outsider"})
	forged_hit = dict(hit, user={"login": "outsider"})
	pr_hit = dict(hit, pull_request={})
	run_dir = tmp_path / "forged"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hr_step(run_dir, comments=_hr_comments([forged_comment]),
		search=[forged_hit, pr_hit])
	assert [call for call in calls if _hr_is_create(call)]
	assert "HEAL_REFILE issue=11633 new=11700 outcome=filed reason=-" in proc.stdout + proc.stderr


def test_heal_refile_step_non_heal_issue_untouched(tmp_path):
	cases = (
		# A non-heal issue gets no note in its blocked comment.
		("non_heal", {"labels": ("ai:planning",)}, None),
		("untrusted", {"comments": _hr_comments(answer_author="outsider", answer_association="CONTRIBUTOR")},
			"Heal re-file skipped: not_refile_shape:untrusted_answer"),
		("search_failed", {"env_extra": {"FAKE_SEARCH_FAIL": "1"}}, "Heal re-file skipped: search_failed"),
	)
	for case, kwargs, note in cases:
		run_dir = tmp_path / case
		run_dir.mkdir()
		proc, calls, github_output, _created = _run_hr_step(run_dir, **kwargs)
		assert proc.returncode == 0, (case, proc.stdout + proc.stderr)
		assert _hr_writes(calls) == [], case
		lines = github_output.splitlines()
		assert "outcome=skipped" in lines, (case, lines)
		if note is None:
			assert not [line for line in lines if line.startswith("note=")], (case, lines)
		else:
			assert f"note={note}" in lines, (case, lines)
	run_dir = tmp_path / "off"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hr_step(run_dir, env_extra={"HEAL_REFILE_ENABLED": "Off"})
	assert calls == [] and "outcome=skipped" in github_output.splitlines()
	assert "HEAL_REFILE issue=11633 new=- outcome=skipped reason=disabled" in proc.stdout


def test_heal_refile_step_create_failure_closes_nothing(tmp_path):
	proc, calls, github_output, _created = _run_hr_step(tmp_path, env_extra={"FAKE_CREATE_FAIL": "1"})
	assert proc.returncode == 0
	assert not [call for call in calls if call[:2] in (["issue", "edit"], ["issue", "close"])]
	assert "outcome=failed" in github_output.splitlines()
	assert "reason=create_failed" in proc.stdout


def test_heal_refile_step_newer_answer_writes_nothing(tmp_path):
	newer = {"id": 9, "body": "/answer Q1: B", "created_at": "2026-12-10T12:00:00Z", "user": {"login": "maintainer"},
		"author_association": "MEMBER"}
	proc, calls, github_output, _created = _run_hr_step(tmp_path, fresh_comments=_hr_comments([newer]))
	assert proc.returncode == 0
	assert _hr_writes(calls) == []
	assert "note=Heal re-file skipped: answer_superseded" in github_output.splitlines()


def test_heal_refile_step_close_failure_reports_the_new_issue(tmp_path):
	proc, calls, github_output, _created = _run_hr_step(tmp_path, env_extra={"FAKE_CLOSE_FAIL": "1"})
	assert proc.returncode == 0
	lines = github_output.splitlines()
	assert "outcome=failed" in lines and "outcome=closed" not in lines
	assert any(line.startswith("note=Heal re-file: the fix was re-filed as #11700") for line in lines)
	assert "HEAL_REFILE issue=11633 new=11700 outcome=filed reason=close_failed" in proc.stdout
	# Only the marker comment, so a rerun finds #11700 without the search.
	comments = [call for call in calls if call[0] == "api" and "-f" in call and "/comments" in call[1]]
	assert len(comments) == 1
	body = comments[0][comments[0].index("-f") + 1]
	assert body.rstrip().splitlines()[-1] == "<!-- ai:heal-refile:v1 source=11633 new=11700 -->"


def test_heal_refile_step_create_failure_logs_failed(tmp_path):
	proc, _calls, _github_output, _created = _run_hr_step(tmp_path, env_extra={"FAKE_CREATE_FAIL": "1"})
	assert "HEAL_REFILE issue=11633 new=- outcome=failed reason=create_failed" in proc.stdout


def test_heal_refile_step_reuses_open_refile_of_same_lineage_root(tmp_path):
	root = "a" * 64
	body = "<!-- workflow-failure-heal:root=" + root + " -->\n" + HR_HEAL_BODY
	root_marker = "<!-- ai:heal-refile-root:v1 root=" + root + " -->"
	hit = {"number": 11650, "state": "open", "user": {"login": PIPELINE},
		"body": "x\nfiles_touched:\n  - .github/workflows/bar.yml\n  - scripts/foo.py\n  - tests/**\n\n"
			"- Source issue: #11600\n\n" + root_marker + "\n<!-- ai:heal-refile:v1 source=11600 -->"}
	run_dir = tmp_path / "open"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hr_step(run_dir, heal_body=body, search=[hit])
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	searches = [call for call in calls if "search/issues" in call]
	assert len(searches) == 2 and any("is:open" in arg for arg in searches[1])
	assert not [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11650" in github_output.splitlines()
	assert "HEAL_REFILE issue=11633 new=11650 outcome=exists reason=-" in output
	# A closed re-file of the same root does not count: the fix is filed again.
	run_dir = tmp_path / "closed"
	run_dir.mkdir()
	proc, calls, _github_output, created = _run_hr_step(run_dir, heal_body=body, search=[dict(hit, state="closed")])
	assert [call for call in calls if _hr_is_create(call)]
	assert root_marker in created.splitlines()
	# An open re-file of the same root whose files_touched lacks a path this
	# decision names is not reused: the new decision is filed.
	run_dir = tmp_path / "uncovered"
	run_dir.mkdir()
	uncovered = dict(hit, body=hit["body"].replace("  - scripts/foo.py\n", "  - scripts/other.py\n"))
	proc, calls, github_output, created = _run_hr_step(run_dir, heal_body=body, search=[uncovered])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11700" in github_output.splitlines()
	assert "  - scripts/foo.py" in created.splitlines()


def test_heal_refile_step_rerun_after_close_failure_posts_the_explanation(tmp_path):
	# Only the close-failure marker comment exists: reuse #11700, close, and
	# still post the "Re-filed as #M:" explanation with the reopen guidance.
	marker = {"id": 3, "body": "Re-filed as #11700, but closing this heal issue failed (label=applied close=failed); "
		"a rerun reuses #11700.\n\n<!-- ai:heal-refile:v1 source=11633 new=11700 -->",
		"created_at": "2026-12-10T12:00:00Z", "user": {"login": PIPELINE}, "author_association": "OWNER"}
	proc, calls, github_output, _created = _run_hr_step(tmp_path, comments=_hr_comments([marker]))
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert not [call for call in calls if "search/issues" in call or _hr_is_create(call)]
	comments = [call for call in calls if call[0] == "api" and "-f" in call and "/comments" in call[1]]
	assert len(comments) == 1
	body = comments[0][comments[0].index("-f") + 1]
	assert body.startswith("body=Re-filed as #11700:") and "HEAL_REFILE_ENABLED" in body
	assert "outcome=closed" in github_output.splitlines()
	assert "HEAL_REFILE issue=11633 new=11700 outcome=exists reason=- comment=posted" in output


# ---------------------------------------------------------------------------
# Issue #12597: "Re-file out-of-scope heal plan" files one normal issue for a
# heal plan held as heal_scope_plan_out_of_scope, then closes the heal issue.

HSR_STEP = "Re-file out-of-scope heal plan"
HSR_ISSUE = "11470"
HSR_PLAN = "Implementation Plan\n\nfiles_touched:\n  - scripts/x.sh\nEdit `scripts/foo.py`.\n"


def _hsr_hold() -> dict:
	import base64
	b64 = base64.b64encode(json.dumps(["scripts/foo.py"]).encode("utf-8")).decode("ascii")
	return {"id": 50, "created_at": "2026-12-10T10:00:00Z", "user": {"login": PIPELINE}, "author_association": "NONE",
		"body": "**Automatic approval withheld**\n\n<!-- ai:automation-path-plan-hold:v1 issue="
			f"{HSR_ISSUE} reason=heal_scope_plan_out_of_scope source=plan paths={b64} -->"}


def _hsr_marker(new="11700", *, close_failed=False) -> dict:
	lead = (f"Re-filed as #{new}, but closing this heal issue failed; a rerun reuses #{new}."
		if close_failed else f"Re-filed as #{new}: the held plan changes files outside this heal issue's scope.")
	return {"id": 60, "created_at": "2026-12-10T12:00:00Z", "user": {"login": PIPELINE}, "author_association": "OWNER",
		"body": f"{lead}\n\n<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} new={new} -->"}


def _run_hsr_step(tmp_path: Path, *, comments=None, labels=("ai:workflow-heal", "ai:engine-claude"), search=None,
	env_extra=None, heal_body=HR_HEAL_BODY):
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	support = work / ".codex-workflow-src" / "scripts"
	support.mkdir(parents=True, exist_ok=True)
	for name in ("plan_superseded_merged_pr.py", "files_touched_scope_guard.py", "auto_decisions.py"):
		shutil.copy2(REPO_ROOT / "scripts" / name, support / name)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(HR_FAKE_GH)
	gh.chmod(0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	meta = runtime / "issue_meta.json"
	meta.write_text(json.dumps({"number": int(HSR_ISSUE), "state": "open", "title": "Heal: plan step crashed",
		"body": heal_body, "user": {"login": PIPELINE}, "labels": [{"name": name} for name in labels]}))
	fresh = runtime / "fresh_comments.json"
	fresh.write_text(json.dumps([_hsr_hold()] if comments is None else comments))
	search_file = runtime / "search.json"
	search_file.write_text(json.dumps({"items": search or []}))
	plan_file = runtime / "codex_output.txt"
	plan_file.write_text(HSR_PLAN)
	github_output = tmp_path / "github_output"
	github_output.write_text("")
	log = tmp_path / "gh.log"
	created_body = tmp_path / "created_body.md"
	env = {
		"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"GH_LOG": str(log), "FAKE_LOGIN": PIPELINE, "FAKE_FRESH_COMMENTS": str(fresh),
		"FAKE_SEARCH": str(search_file), "FAKE_CREATED_BODY": str(created_body),
		"GITHUB_OUTPUT": str(github_output), "RUNTIME_DIR": str(runtime),
		"ISSUE_META_FILE": str(meta), "CODEX_OUTPUT_FILE": str(plan_file), "PLAN_COMMENT_ID": "777",
		"ISSUE_NUMBER": HSR_ISSUE, "REPO_SLUG": REPO, "HEAL_SCOPE_REFILE_ENABLED": "true",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(env_extra or {})
	proc = subprocess.run(["bash", "-c", _step_run(HSR_STEP)], cwd=str(work), env=env, text=True,
		capture_output=True, timeout=120)
	calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
	created = created_body.read_text() if created_body.exists() else ""
	return proc, calls, github_output.read_text(), created


def _hsr_comment_posts(calls: list[list[str]]) -> list[str]:
	return [call[call.index("-f") + 1] for call in calls
		if call[0] == "api" and "-f" in call and call[1].endswith(f"/issues/{HSR_ISSUE}/comments")]


def test_heal_scope_refile_step_order_and_gating():
	names = _step_names()
	assert names.index(HSR_STEP) == names.index("Auto-approve clear plan") + 1
	assert names.index(HSR_STEP) < names.index("Telegram plan notification")
	block = "\n".join(_step_block(HSR_STEP))
	assert "        id: heal_scope_refile" in block
	assert "        continue-on-error: true" in block
	assert ("        if: env.SKIP_PLAN != 'true' && "
		"steps.auto_approve.outputs.auto_approve_hold_reason == 'heal_scope_plan_out_of_scope'") in block
	assert "HEAL_SCOPE_REFILE_ENABLED: ${{ vars.HEAL_SCOPE_REFILE_ENABLED || 'true' }}" in block
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in block
	body = _step_run(HSR_STEP)
	assert "${{" not in body
	assert 'python3 -I -B "${helper}" heal-scope-refile' in body
	assert ".codex-workflow-src/scripts/plan_superseded_merged_pr.py" in body
	assert '"${HEAL_SCOPE_REFILE_ENABLED:-true}"' in body
	assert "ai:not-planned-decision" not in body
	notify = "\n".join(_step_block("Telegram plan notification"))
	assert "steps.heal_scope_refile.outputs.outcome != 'closed'" in notify


def test_heal_scope_refile_step_files_once_and_closes(tmp_path):
	proc, calls, github_output, created = _run_hsr_step(tmp_path)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	writes = _hr_writes(calls)
	assert _hr_is_create(writes[0])
	assert "labels[]=ai:engine-claude" in writes[0]
	assert writes[1][:2] == ["issue", "close"] and writes[1][writes[1].index("--reason") + 1] == "not planned"
	assert writes[2][:2] == ["issue", "edit"] and "ai:closed" in writes[2] and "ai:awaiting-approval" in writes[2]
	assert not any("ai:not-planned-decision" in arg for call in writes for arg in call)
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and len(writes) == 4
	assert posts[0].startswith("body=Re-filed as #11700:") and "HEAL_SCOPE_REFILE_ENABLED" in posts[0]
	assert posts[0].rstrip().endswith(f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} new=11700 -->")
	searches = [call for call in calls if "search/issues" in call]
	assert len(searches) == 1 and any(f"heal={HSR_ISSUE}" in arg for arg in searches[0])
	assert calls.index(searches[0]) < calls.index(writes[0])
	assert created.rstrip().splitlines()[-1] == f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} plan_comment=777 -->"
	assert "> Edit `scripts/foo.py`." in created
	assert "files_touched:\n  - tests/**\n  - changelog.d/*\n  - agents.d/*\n" in created
	assert "- `scripts/foo.py`" in created.splitlines()
	lines = github_output.splitlines()
	assert "outcome=closed" in lines and "new_issue=11700" in lines
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=11700 outcome=filed reason=- comment=posted" in output


def test_heal_scope_refile_step_rerun_with_marker_files_nothing(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, comments=[_hsr_hold(), _hsr_marker()])
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert not [call for call in calls if "search/issues" in call or _hr_is_create(call)]
	assert _hsr_comment_posts(calls) == []
	assert "outcome=closed" in github_output.splitlines()
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=11700 outcome=exists reason=- comment=present" in output


def test_heal_scope_refile_step_search_hit_files_nothing(tmp_path):
	hit = {"number": 11701, "state": "closed", "user": {"login": PIPELINE},
		"body": f"x\n\n<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} plan_comment=1 -->"}
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, search=[hit])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert not [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11701" in github_output.splitlines()
	# A hit by another author, or a PR, is ignored.
	for index, bad in enumerate((dict(hit, user={"login": "mallory"}), dict(hit, pull_request={}))):
		run_dir = tmp_path / f"bad{index}"
		run_dir.mkdir()
		_proc, calls, _github_output, _created = _run_hsr_step(run_dir, search=[bad])
		assert [call for call in calls if _hr_is_create(call)]


def test_heal_scope_refile_step_switch_off_makes_no_calls(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, env_extra={"HEAL_SCOPE_REFILE_ENABLED": "Off"})
	assert proc.returncode == 0
	assert calls == []
	assert "outcome=skipped" in github_output.splitlines()
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=- outcome=skipped reason=disabled" in proc.stdout


def test_heal_scope_refile_step_create_failure_closes_nothing(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, env_extra={"FAKE_CREATE_FAIL": "1"})
	assert proc.returncode == 0
	assert not [call for call in calls if call[:2] in (["issue", "edit"], ["issue", "close"])]
	assert _hsr_comment_posts(calls) == []
	assert "outcome=failed" in github_output.splitlines()
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=- outcome=failed reason=create_failed" in proc.stdout


def test_heal_scope_refile_step_search_failure_writes_nothing(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, env_extra={"FAKE_SEARCH_FAIL": "1"})
	assert proc.returncode == 0
	assert _hr_writes(calls) == []
	assert "outcome=skipped" in github_output.splitlines()
	assert "reason=search_failed" in proc.stdout


def test_heal_scope_refile_step_close_failure_then_rerun(tmp_path):
	run_dir = tmp_path / "first"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hsr_step(run_dir, env_extra={"FAKE_CLOSE_FAIL": "1"})
	assert proc.returncode == 0
	lines = github_output.splitlines()
	assert "outcome=failed" in lines and "outcome=closed" not in lines and "new_issue=11700" in lines
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=11700 outcome=failed reason=close_failed" in proc.stdout
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and "closing this heal issue failed" in posts[0]
	assert posts[0].rstrip().splitlines()[-1] == f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} new=11700 -->"
	# The rerun reuses #11700 and posts the explanation once the close works.
	run_dir = tmp_path / "rerun"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hsr_step(run_dir,
		comments=[_hsr_hold(), _hsr_marker(close_failed=True)])
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert not [call for call in calls if "search/issues" in call or _hr_is_create(call)]
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and posts[0].startswith("body=Re-filed as #11700:")
	assert "outcome=closed" in github_output.splitlines()


def test_heal_scope_refile_step_non_heal_issue_untouched(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, labels=("ai:engine-claude",))
	assert proc.returncode == 0
	assert _hr_writes(calls) == []
	assert not [call for call in calls if "search/issues" in call]
	assert "outcome=skipped" in github_output.splitlines()
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=- outcome=skipped reason=not_heal_issue" in proc.stdout


def test_heal_scope_refile_step_without_helper_skips(tmp_path):
	proc, calls, github_output, _created = _run_hsr_step(tmp_path)
	shutil.rmtree(tmp_path / "work" / ".codex-workflow-src")
	(tmp_path / "gh.log").unlink()
	proc = subprocess.run(["bash", "-c", _step_run(HSR_STEP)], cwd=str(tmp_path / "work"), text=True,
		capture_output=True, timeout=60, env={"PATH": "/usr/bin:/bin", "ISSUE_NUMBER": HSR_ISSUE,
			"GITHUB_OUTPUT": str(tmp_path / "github_output"), "HEAL_SCOPE_REFILE_ENABLED": "true"})
	assert proc.returncode == 0
	assert not (tmp_path / "gh.log").exists()
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=- outcome=skipped reason=helper_missing" in proc.stdout


def test_heal_scope_refile_step_root_hit_reused_only_when_it_covers_the_plan_paths(tmp_path):
	root = "c" * 64
	heal_body = f"<!-- workflow-failure-heal:root={root} -->\n" + HR_HEAL_BODY
	root_line = f"<!-- ai:heal-scope-refile-root:v1 root={root} -->"
	covering = {"number": 11702, "state": "open", "user": {"login": PIPELINE},
		"body": f"x\n\n- `scripts/foo.py`\n\n{root_line}\n<!-- ai:heal-scope-refile:v1 heal=11000 plan_comment=1 -->"}
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, search=[covering], heal_body=heal_body)
	output = proc.stdout + proc.stderr
	assert proc.returncode == 0, output
	assert not [call for call in calls if _hr_is_create(call)]
	assert len([call for call in calls if "search/issues" in call]) == 2
	assert "new_issue=11702" in github_output.splitlines()
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and posts[0].startswith("body=Re-filed as #11702:")
	assert "earlier heal generation" in posts[0] and "held plan was added to #11702 as a comment" in posts[0]
	assert "The new issue carries the held plan" not in posts[0]
	# The held plan is copied onto #11702 before the heal issue is closed.
	copies = [call for call in calls if call[0] == "api" and call[1] == f"repos/{REPO}/issues/11702/comments"]
	assert len(copies) == 1 and calls.index(copies[0]) < calls.index(next(c for c in calls if c[:2] == ["issue", "close"]))
	copy = (tmp_path / "runtime" / "plan_heal_scope_refile_root_comment.md").read_text()
	assert "> Edit `scripts/foo.py`." in copy
	assert copy.rstrip().splitlines()[-1] == f"<!-- ai:heal-scope-refile-plan:v1 heal={HSR_ISSUE} plan_comment=777 -->"
	assert f"HEAL_SCOPE_REFILE issue={HSR_ISSUE} new=11702 outcome=exists reason=- comment=posted" in output
	# An open root hit that does not list this plan's out-of-scope files is not
	# reused: a new re-file carrying this plan is created.
	run_dir = tmp_path / "uncovered"
	run_dir.mkdir()
	other = dict(covering, body=covering["body"].replace("scripts/foo.py", "scripts/other.py"))
	proc, calls, github_output, created = _run_hsr_step(run_dir, search=[other], heal_body=heal_body)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11700" in github_output.splitlines()
	assert root_line in created.splitlines()
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and "The new issue carries the held plan" in posts[0]


def test_heal_scope_refile_step_root_hit_copy_failure_files_a_new_refile(tmp_path):
	root = "d" * 64
	heal_body = f"<!-- workflow-failure-heal:root={root} -->\n" + HR_HEAL_BODY
	covering = {"number": 11702, "state": "open", "user": {"login": PIPELINE},
		"body": f"x\n\n- `scripts/foo.py`\n\n<!-- ai:heal-scope-refile-root:v1 root={root} -->"}
	proc, calls, github_output, created = _run_hsr_step(tmp_path, search=[covering], heal_body=heal_body,
		env_extra={"FAKE_COMMENT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert [call for call in calls if _hr_is_create(call)]
	assert "new_issue=11700" in github_output.splitlines()
	assert "> Edit `scripts/foo.py`." in created


def test_heal_scope_refile_step_root_reuse_close_failure_rerun_keeps_wording(tmp_path):
	root = "e" * 64
	heal_body = f"<!-- workflow-failure-heal:root={root} -->\n" + HR_HEAL_BODY
	covering = {"number": 11702, "state": "open", "user": {"login": PIPELINE},
		"body": f"x\n\n- `scripts/foo.py`\n\n<!-- ai:heal-scope-refile-root:v1 root={root} -->"}
	run_dir = tmp_path / "first"
	run_dir.mkdir()
	proc, calls, _github_output, _created = _run_hsr_step(run_dir, search=[covering], heal_body=heal_body,
		env_extra={"FAKE_CLOSE_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1
	note = posts[0][len("body="):]
	assert note.rstrip().splitlines()[-2:] == ["<!-- ai:heal-scope-refile-root-reused:v1 new=11702 -->",
		f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} new=11702 -->"]
	marker = dict(_hsr_marker("11702", close_failed=True), body=note)
	run_dir = tmp_path / "rerun"
	run_dir.mkdir()
	proc, calls, github_output, _created = _run_hsr_step(run_dir, comments=[_hsr_hold(), marker],
		heal_body=heal_body)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert not [call for call in calls if "search/issues" in call or _hr_is_create(call)]
	posts = _hsr_comment_posts(calls)
	assert len(posts) == 1 and "earlier heal generation" in posts[0]
	assert "The new issue carries the held plan" not in posts[0]
	assert "outcome=closed" in github_output.splitlines()


def test_heal_scope_refile_step_root_hit_lost_copy_response_reuses_the_refile(tmp_path):
	# The copy POST "fails" but GitHub accepted it: the one read of #M finds the
	# pipeline-login copy marker, so no second re-file is created.
	root = "f" * 64
	heal_body = f"<!-- workflow-failure-heal:root={root} -->\n" + HR_HEAL_BODY
	covering = {"number": 11702, "state": "open", "user": {"login": PIPELINE},
		"body": f"x\n\n- `scripts/foo.py`\n\n<!-- ai:heal-scope-refile-root:v1 root={root} -->"}
	copy = {"id": 70, "created_at": "2026-12-10T11:00:00Z", "user": {"login": PIPELINE}, "author_association": "OWNER",
		"body": f"> plan\n\n<!-- ai:heal-scope-refile-plan:v1 heal={HSR_ISSUE} plan_comment=777 -->"}
	proc, calls, github_output, _created = _run_hsr_step(tmp_path, comments=[_hsr_hold(), copy], search=[covering],
		heal_body=heal_body, env_extra={"FAKE_COMMENT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert not [call for call in calls if _hr_is_create(call)]
	assert [call for call in calls if "--paginate" in call and f"repos/{REPO}/issues/11702/comments?per_page=100" in call]
	assert "new_issue=11702" in github_output.splitlines()
	# The same marker from another author does not count.
	run_dir = tmp_path / "forged"
	run_dir.mkdir()
	forged = dict(copy, user={"login": "mallory"})
	proc, calls, github_output, _created = _run_hsr_step(run_dir, comments=[_hsr_hold(), forged], search=[covering],
		heal_body=heal_body, env_extra={"FAKE_COMMENT_FAIL": "1"})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert [call for call in calls if _hr_is_create(call)]
	assert "may have been posted to #11702" in proc.stdout + proc.stderr
