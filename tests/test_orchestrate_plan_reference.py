"""Contract tests for scripts/orchestrate_plan_reference.py and its wiring (issue #10461).

The orchestrator decomposer has no shell, so `orchestrate.yml` step "Fetch
referenced plan" reads each plan a reference-only `project_description` names
(`- Path:` / `- Branch:` / `- PR:` groups) from the run's own repository, and
"Build Codex prompt" appends it under `=== REFERENCED PLAN ===`. A fake `gh`
placed first on PATH records every call and answers from fixtures.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "orchestrate_plan_reference.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate.yml"
PROMPTS = (
	REPO_ROOT / "prompts" / "mode-orchestrate.txt",
	REPO_ROOT / "prompts" / "_templates" / "mode-orchestrate.txt",
)
REPO = "acme/widgets"
PREFIX = "ORCHESTRATE_PLAN_REFERENCE"

FAKE_GH = """#!{python}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps(args) + "\\n")
fixtures = json.loads(open(os.environ["FAKE_GH_FIXTURES"], encoding="utf-8").read())
endpoint = args[1] if len(args) > 1 and args[0] == "api" else ""
answer = fixtures.get(endpoint, {{"rc": 1, "stderr": "gh: Not Found (HTTP 404)"}})
sys.stdout.write(answer.get("stdout", ""))
sys.stderr.write(answer.get("stderr", ""))
sys.exit(answer.get("rc", 0))
"""


def _contents(text: str, size: int | None = None) -> dict:
	raw = text.encode("utf-8")
	encoded = base64.encodebytes(raw).decode("ascii")
	body = {"type": "file", "size": len(raw) if size is None else size, "encoding": "base64", "content": encoded}
	return {"stdout": json.dumps(body)}


def _pr(head_ref: str, full_name: str | None) -> dict:
	head_repo = None if full_name is None else {"full_name": full_name}
	return {"stdout": json.dumps({"head": {"ref": head_ref, "repo": head_repo}})}


def _contents_endpoint(path: str, ref: str) -> str:
	from urllib.parse import quote

	return f"repos/{REPO}/contents/{path}?ref={quote(ref, safe='')}"


def _run(tmp_path: Path, description: str, fixtures: dict | None = None, env_extra: dict | None = None, checkout: Path | None = None):
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
	gh.chmod(0o755)
	log = tmp_path / "gh_calls.log"
	log.write_text("", encoding="utf-8")
	fixture_file = tmp_path / "fixtures.json"
	fixture_file.write_text(json.dumps(fixtures or {}), encoding="utf-8")
	desc = tmp_path / "description.txt"
	desc.write_text(description, encoding="utf-8")
	if checkout is None:
		checkout = tmp_path / "checkout"
		checkout.mkdir(exist_ok=True)
	out = tmp_path / "referenced_plan.txt"
	env = {k: v for k, v in os.environ.items() if k != "ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED"}
	env.update(
		{
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"FAKE_GH_LOG": str(log),
			"FAKE_GH_FIXTURES": str(fixture_file),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	env.update(env_extra or {})
	proc = subprocess.run(
		[sys.executable, "-B", str(SCRIPT), "--description-file", str(desc), "--repo", REPO, "--checkout", str(checkout), "--out", str(out)],
		capture_output=True,
		text=True,
		env=env,
		timeout=60,
	)
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
	return proc, out, calls


def _lines(proc) -> list[str]:
	return [line for line in proc.stdout.splitlines() if line.startswith(PREFIX)]


def test_plan_in_checkout_is_read_without_a_call(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "docs" / "plans").mkdir(parents=True)
	(checkout / "docs" / "plans" / "a-plan.md").write_text("# Plan A\nPhase 1\n", encoding="utf-8")
	proc, out, calls = _run(tmp_path, "Title\n- Path: docs/plans/a-plan.md\n- Branch: feature/x\n", checkout=checkout)
	assert proc.returncode == 0
	assert calls == []
	assert f"{PREFIX} path=docs/plans/a-plan.md ref=default outcome=on_default" in _lines(proc)
	assert out.read_text(encoding="utf-8") == "--- plan: docs/plans/a-plan.md (ref default) ---\n# Plan A\nPhase 1\n"
	assert "Phase 1" not in proc.stdout


def test_symlinked_checkout_copy_is_not_used(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "docs").mkdir(parents=True)
	secret = tmp_path / "outside.md"
	secret.write_text("outside\n", encoding="utf-8")
	(checkout / "docs" / "p.md").symlink_to(secret)
	proc, out, calls = _run(tmp_path, "- Path: docs/p.md\n", checkout=checkout)
	assert proc.returncode == 0 and not out.exists() and calls == []
	assert f"{PREFIX} path=docs/p.md ref=- outcome=not_found" in _lines(proc)


def test_plan_on_a_branch_uses_one_contents_call(tmp_path: Path) -> None:
	endpoint = _contents_endpoint("docs/plans/b-plan.md", "claude/x y")
	fixtures = {endpoint: _contents("# Plan B\n")}
	proc, out, calls = _run(tmp_path, "T\n- Path: `docs/plans/b-plan.md`\n- Branch: claude/x y\n", fixtures)
	# "claude/x y" fails the ref check (space), so nothing is called.
	assert calls == [] and not out.exists()
	assert f"{PREFIX} path=docs/plans/b-plan.md ref=<invalid> outcome=invalid_ref" in _lines(proc)

	endpoint = _contents_endpoint("docs/plans/b-plan.md", "claude/modest-lamport")
	assert "ref=claude%2Fmodest-lamport" in endpoint
	fixtures = {endpoint: _contents("# Plan B\n")}
	proc, out, calls = _run(tmp_path, "T\n- Path: `docs/plans/b-plan.md`\n- Branch: <claude/modest-lamport>\n- PR: none\n", fixtures)
	assert proc.returncode == 0
	assert calls == [["api", endpoint]]
	assert f"{PREFIX} path=docs/plans/b-plan.md ref=claude/modest-lamport outcome=inlined" in _lines(proc)
	assert out.read_text(encoding="utf-8") == "--- plan: docs/plans/b-plan.md (ref claude/modest-lamport) ---\n# Plan B\n"
	summary = [line for line in _lines(proc) if "plans=" in line]
	assert summary == [f"{PREFIX} plans=1 inlined=1 bytes={out.stat().st_size} ignored=0"]


def test_pr_only_reference_reads_pr_then_contents(tmp_path: Path) -> None:
	fixtures = {
		f"repos/{REPO}/pulls/42": _pr("feature/plan", REPO.upper()),
		_contents_endpoint("docs/c.md", "feature/plan"): _contents("C text"),
	}
	proc, out, calls = _run(tmp_path, f"* path: docs/c.md\n* PR: https://github.com/{REPO}/pull/42\n", fixtures)
	assert proc.returncode == 0
	assert calls == [["api", f"repos/{REPO}/pulls/42"], ["api", _contents_endpoint("docs/c.md", "feature/plan")]]
	assert out.read_text(encoding="utf-8") == "--- plan: docs/c.md (ref feature/plan) ---\nC text\n"


def test_foreign_repo_pr_url_is_refused_without_a_call(tmp_path: Path) -> None:
	proc, out, calls = _run(tmp_path, "- Path: docs/c.md\n- PR: https://github.com/evil/widgets/pull/1\n")
	assert proc.returncode == 0 and calls == [] and not out.exists()
	assert f"{PREFIX} path=docs/c.md ref=- outcome=foreign_repo" in _lines(proc)


def test_fork_head_pr_is_refused_before_contents(tmp_path: Path) -> None:
	for head_repo in ("fork/widgets", None):
		fixtures = {f"repos/{REPO}/pulls/7": _pr("main", head_repo)}
		proc, out, calls = _run(tmp_path, f"- Path: docs/c.md\n- PR: https://github.com/{REPO}/pull/7\n", fixtures)
		assert calls == [["api", f"repos/{REPO}/pulls/7"]]
		assert f"{PREFIX} path=docs/c.md ref=- outcome=foreign_repo" in _lines(proc)
		assert not out.exists()


def test_invalid_paths_are_refused_without_a_call(tmp_path: Path) -> None:
	for bad in ("../x.md", "docs/../a.md", "src/a.md", "docs/a.txt", "docs//a.md", "docs/./a.md"):
		proc, out, calls = _run(tmp_path, f"- Path: {bad}\n- Branch: main\n")
		assert proc.returncode == 0 and calls == [] and not out.exists(), bad
		assert f"{PREFIX} path=<invalid> ref=- outcome=invalid_path" in _lines(proc), bad


def test_invalid_branch_and_pr_url_give_invalid_ref(tmp_path: Path) -> None:
	for branch in ("-rf", "a..b", "x.lock", "/abs", "trailing/"):
		proc, _out, calls = _run(tmp_path, f"- Path: docs/a.md\n- Branch: {branch}\n")
		assert calls == [] and f"{PREFIX} path=docs/a.md ref=<invalid> outcome=invalid_ref" in _lines(proc), branch
	proc, _out, calls = _run(tmp_path, "- Path: docs/a.md\n- PR: http://github.com/acme/widgets/pull/1\n")
	assert calls == [] and f"{PREFIX} path=docs/a.md ref=<invalid> outcome=invalid_ref" in _lines(proc)


def test_over_size_is_refused(tmp_path: Path) -> None:
	endpoint = _contents_endpoint("docs/a.md", "b")
	proc, out, _calls = _run(tmp_path, "- Path: docs/a.md\n- Branch: b\n", {endpoint: _contents("small", size=204801)})
	assert f"{PREFIX} path=docs/a.md ref=b outcome=too_large" in _lines(proc) and not out.exists()
	proc, out, _calls = _run(tmp_path, "- Path: docs/a.md\n- Branch: b\n", {endpoint: _contents("x" * 204801, size=10)})
	assert f"{PREFIX} path=docs/a.md ref=b outcome=too_large" in _lines(proc) and not out.exists()
	checkout = tmp_path / "big"
	(checkout / "docs").mkdir(parents=True)
	(checkout / "docs" / "a.md").write_text("x" * 204801, encoding="utf-8")
	proc, out, calls = _run(tmp_path, "- Path: docs/a.md\n", checkout=checkout)
	assert calls == [] and f"{PREFIX} path=docs/a.md ref=default outcome=too_large" in _lines(proc) and not out.exists()


def test_three_plans_inlined_and_a_fourth_ignored(tmp_path: Path) -> None:
	fixtures = {_contents_endpoint(f"docs/p{i}.md", "br"): _contents(f"plan {i}\n") for i in range(1, 5)}
	description = "".join(f"- Path: docs/p{i}.md\n- Branch: br\n" for i in range(1, 5))
	description += "- Path: docs/p1.md\n- Branch: other\n"
	proc, out, calls = _run(tmp_path, description, fixtures)
	assert [c[1] for c in calls] == [_contents_endpoint(f"docs/p{i}.md", "br") for i in range(1, 4)]
	text = out.read_text(encoding="utf-8")
	for i in range(1, 4):
		assert f"--- plan: docs/p{i}.md (ref br) ---\nplan {i}\n" in text
	assert "p4" not in text
	assert any(line.endswith("ignored=1") and "plans=3 inlined=3" in line for line in _lines(proc))


def test_three_pr_only_plans_stay_within_six_calls(tmp_path: Path) -> None:
	fixtures = {}
	description = ""
	for i in range(1, 4):
		fixtures[f"repos/{REPO}/pulls/{i}"] = _pr(f"h{i}", REPO)
		fixtures[_contents_endpoint(f"docs/p{i}.md", f"h{i}")] = _contents(f"plan {i}")
		description += f"- Path: docs/p{i}.md\n- PR: https://github.com/{REPO}/pull/{i}/\n"
	proc, out, calls = _run(tmp_path, description, fixtures)
	assert len(calls) == 6
	assert any("plans=3 inlined=3" in line for line in _lines(proc))


def test_branch_placeholder_does_not_hide_the_pr_fallback(tmp_path: Path) -> None:
	for placeholder in ("none", "N/A", "-"):
		fixtures = {
			f"repos/{REPO}/pulls/9": _pr("feature/plan", REPO),
			_contents_endpoint("docs/c.md", "feature/plan"): _contents("C\n"),
		}
		description = f"- Path: docs/c.md\n- Branch: {placeholder}\n- PR: https://github.com/{REPO}/pull/9\n"
		proc, out, calls = _run(tmp_path, description, fixtures)
		assert calls == [["api", f"repos/{REPO}/pulls/9"], ["api", _contents_endpoint("docs/c.md", "feature/plan")]], placeholder
		assert f"{PREFIX} path=docs/c.md ref=feature/plan outcome=inlined" in _lines(proc), placeholder
		assert out.read_text(encoding="utf-8") == "--- plan: docs/c.md (ref feature/plan) ---\nC\n"


def test_invalid_branch_falls_back_to_the_pr(tmp_path: Path) -> None:
	fixtures = {
		f"repos/{REPO}/pulls/5": _pr("feature/plan", REPO),
		_contents_endpoint("docs/c.md", "feature/plan"): _contents("C\n"),
	}
	description = f"- Path: docs/c.md\n- Branch: a..b\n- PR: https://github.com/{REPO}/pull/5\n"
	proc, out, calls = _run(tmp_path, description, fixtures)
	assert calls == [["api", f"repos/{REPO}/pulls/5"], ["api", _contents_endpoint("docs/c.md", "feature/plan")]]
	assert f"{PREFIX} path=docs/c.md ref=feature/plan outcome=inlined" in _lines(proc)
	assert out.read_text(encoding="utf-8") == "--- plan: docs/c.md (ref feature/plan) ---\nC\n"


def test_branch_with_plus_is_read(tmp_path: Path) -> None:
	endpoint = _contents_endpoint("docs/c.md", "feature/plan+docs")
	assert "ref=feature%2Fplan%2Bdocs" in endpoint
	proc, out, calls = _run(tmp_path, "- Path: docs/c.md\n- Branch: feature/plan+docs\n", {endpoint: _contents("C\n")})
	assert calls == [["api", endpoint]]
	assert f"{PREFIX} path=docs/c.md ref=feature/plan+docs outcome=inlined" in _lines(proc)
	assert out.exists()


def test_unreadable_bundle_member_has_no_section(tmp_path: Path) -> None:
	fixtures = {_contents_endpoint("docs/p1.md", "br"): _contents("plan 1\n")}
	proc, out, _calls = _run(tmp_path, "- Path: docs/p1.md\n- Branch: br\n- Path: docs/p2.md\n- Branch: br\n", fixtures)
	assert f"{PREFIX} path=docs/p2.md ref=br outcome=not_found" in _lines(proc)
	assert out.read_text(encoding="utf-8") == "--- plan: docs/p1.md (ref br) ---\nplan 1\n"
	assert not (tmp_path / "referenced_plan.txt.tmp").exists()


def test_no_reference_lines_makes_no_call_and_no_file(tmp_path: Path) -> None:
	proc, out, calls = _run(tmp_path, "Title\nBranch: x\nSee docs/plans/a.md for details.\n")
	assert proc.returncode == 0 and calls == [] and not out.exists()
	assert _lines(proc) == [f"{PREFIX} outcome=none"]


def test_switch_values(tmp_path: Path) -> None:
	endpoint = _contents_endpoint("docs/a.md", "b")
	fixtures = {endpoint: _contents("A")}
	description = "- Path: docs/a.md\n- Branch: b\n"
	proc, out, calls = _run(tmp_path, description, fixtures, {"ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED": " False "})
	assert calls == [] and not out.exists() and _lines(proc) == [f"{PREFIX} outcome=disabled"]
	for value in (None, "", "true", "TRUE"):
		extra = {} if value is None else {"ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED": value}
		proc, out, calls = _run(tmp_path, description, fixtures, extra)
		assert out.exists() and "::warning::" not in proc.stdout, value
	proc, out, _calls = _run(tmp_path, description, fixtures, {"ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED": "yes::error::x"})
	assert out.exists()
	assert "::warning::ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED=yes__error__x is not true/false; treating as true" in proc.stdout


def test_read_failure_exits_zero_and_removes_stale_file(tmp_path: Path) -> None:
	endpoint = _contents_endpoint("docs/a.md", "b")
	for answer, outcome in (({"rc": 1, "stderr": "boom"}, "read_failed"), ({"rc": 1, "stderr": "gh: Not Found (HTTP 404)"}, "not_found"), ({"stdout": "not json"}, "read_failed")):
		(tmp_path / "referenced_plan.txt").write_text("stale\n", encoding="utf-8")
		proc, out, _calls = _run(tmp_path, "- Path: docs/a.md\n- Branch: b\n", {endpoint: answer})
		assert proc.returncode == 0
		assert not out.exists()
		assert f"{PREFIX} path=docs/a.md ref=b outcome={outcome}" in _lines(proc)
		assert "boom" not in proc.stdout + proc.stderr


def test_missing_description_file_fails_open(tmp_path: Path) -> None:
	out = tmp_path / "out.txt"
	out.write_text("stale", encoding="utf-8")
	proc = subprocess.run(
		[sys.executable, "-B", str(SCRIPT), "--description-file", str(tmp_path / "missing"), "--repo", REPO, "--checkout", str(tmp_path), "--out", str(out)],
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert proc.returncode == 0 and not out.exists()
	assert f"{PREFIX} outcome=read_failed reason=internal" in proc.stdout


def test_workflow_commands_in_description_are_not_echoed(tmp_path: Path) -> None:
	proc, _out, calls = _run(tmp_path, "- Path: docs/::error::x.md\n- Branch: ::warning::b\n")
	assert calls == []
	assert "::error::" not in proc.stdout and "::warning::" not in proc.stdout


# --- workflow wiring -------------------------------------------------------


def _text_step(step_name: str) -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	return text.split(f"      - name: {step_name}\n", 1)[1].split("\n      - name: ", 1)[0]


def test_fetch_step_sits_before_build_prompt_with_job_token() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	fetch = text.index("      - name: Fetch referenced plan\n")
	assert text.index("      - name: Build persistence context (P7)\n") < fetch < text.index("      - name: Build Codex prompt\n")
	block = _text_step("Fetch referenced plan")
	env, run = block.split("        run: |\n", 1)
	assert "        continue-on-error: true\n" in env
	assert "          GH_TOKEN: ${{ github.token }}\n" in env
	assert "secrets." not in block
	assert "          ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED: ${{ vars.ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED || 'true' }}\n" in env
	assert "          PROJECT_DESCRIPTION: ${{ inputs.project_description }}\n" in env
	assert "${{" not in run
	assert "scripts/orchestrate_plan_reference.py" in run
	assert '--out "${RUNTIME_DIR}/referenced_plan.txt"' in run
	assert "|| true" not in run
	assert '|| echo "ORCHESTRATE_PLAN_REFERENCE outcome=read_failed reason=step_exit rc=$?"' in run
	assert 'else echo "ORCHESTRATE_PLAN_REFERENCE outcome=skipped reason=helper_unavailable"; fi' in run


def _fetch_run_body() -> str:
	return _text_step("Fetch referenced plan").split("        run: |\n", 1)[1]


def test_fetch_step_logs_a_helper_kill_and_a_missing_helper(tmp_path: Path) -> None:
	run = "\n".join(line.strip() for line in _fetch_run_body().splitlines()) + "\n"
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	fake_python = bin_dir / "python3"
	fake_python.write_text("#!/bin/sh\nexit 124\n", encoding="utf-8")
	fake_python.chmod(0o755)
	env = dict(os.environ, RUNTIME_DIR=str(tmp_path), PROJECT_DESCRIPTION="- Path: docs/a.md", GITHUB_REPOSITORY=REPO)
	env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
	work = tmp_path / "work"
	(work / "scripts").mkdir(parents=True)
	proc = subprocess.run(["bash", "-e", "-c", run], cwd=work, env=env, capture_output=True, text=True, timeout=30)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip() == f"{PREFIX} outcome=skipped reason=helper_unavailable"
	(work / "scripts" / "orchestrate_plan_reference.py").write_text("", encoding="utf-8")
	proc = subprocess.run(["bash", "-e", "-c", run], cwd=work, env=env, capture_output=True, text=True, timeout=30)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip() == f"{PREFIX} outcome=read_failed reason=step_exit rc=124"


def test_staging_loads_the_helper_optionally() -> None:
	block = _text_step("Stage workflow support files")
	loop = block.split("for f in orchestrate_plan_reference.py; do\n", 1)[1].split("done\n", 1)[0]
	assert "::notice::" in loop and "continue" in loop and "exit 1" not in loop
	assert '_fetched_scripts+=("${f}")' in loop
	required = block.split("for f in gh_helpers.sh", 1)[1].split("\n", 1)[0]
	assert "orchestrate_plan_reference.py" not in required


def test_build_prompt_appends_block_only_when_file_is_non_empty() -> None:
	block = _text_step("Build Codex prompt")
	run = block.split("        run: |\n", 1)[1]
	description = run.index("printf '%s\\n' \"${PROJECT_DESCRIPTION}\"")
	guard = run.index('if [ -s "${RUNTIME_DIR}/referenced_plan.txt" ]; then')
	gate = run.index('if [ "${PERSIST_ORCH_CONTEXT_ENABLED:-false}" = "true" ]; then')
	assert description < guard < gate
	assert run.index('echo "=== REFERENCED PLAN ==="') > guard


def _prompt_snippet() -> str:
	run = _text_step("Build Codex prompt").split("        run: |\n", 1)[1]
	start = run.index("printf '%s\\n' \"${PROJECT_DESCRIPTION}\"")
	end = run.index("# Orchestrator context (issue #8427, P7)")
	body = "\n".join(line.strip() for line in run[start:end].splitlines())
	return "set -euo pipefail\n{\n" + body + "\n} > \"${OUT}\"\n"


def test_prompt_snippet_is_byte_identical_without_a_plan(tmp_path: Path) -> None:
	snippet = _prompt_snippet()
	env = dict(os.environ, RUNTIME_DIR=str(tmp_path), PROJECT_DESCRIPTION="Title\n- Path: docs/a.md", OUT=str(tmp_path / "prompt.txt"))
	baseline = "Title\n- Path: docs/a.md\n"
	subprocess.run(["bash", "-c", snippet], env=env, check=True, timeout=30)
	assert (tmp_path / "prompt.txt").read_text(encoding="utf-8") == baseline
	(tmp_path / "referenced_plan.txt").write_text("", encoding="utf-8")
	subprocess.run(["bash", "-c", snippet], env=env, check=True, timeout=30)
	assert (tmp_path / "prompt.txt").read_text(encoding="utf-8") == baseline
	(tmp_path / "referenced_plan.txt").write_text("--- plan: docs/a.md (ref b) ---\nA\n", encoding="utf-8")
	subprocess.run(["bash", "-c", snippet], env=env, check=True, timeout=30)
	assert (tmp_path / "prompt.txt").read_text(encoding="utf-8") == baseline + "\n=== REFERENCED PLAN ===\n\n--- plan: docs/a.md (ref b) ---\nA\n"


def test_prompts_name_the_referenced_plan_block() -> None:
	for prompt in PROMPTS:
		text = prompt.read_text(encoding="utf-8")
		assert "=== REFERENCED PLAN ===" in text, prompt
		assert "--- plan: <path> (ref <ref>) ---" in text, prompt
		# A partial block (one bundle member unreadable) must not read as complete.
		assert "The block can\n  be partial" in text, prompt
		assert "`--- plan: <path>` section, and name each such path in `project_summary`." in text, prompt


# --- --meta-out (issue #10944) ----------------------------------------------


def _run_meta(tmp_path: Path, description: str, fixtures: dict | None = None, checkout: Path | None = None):
	meta = tmp_path / "referenced_plan_meta.json"
	original = subprocess.run

	def patched(cmd, *args, **kwargs):
		if isinstance(cmd, list) and str(SCRIPT) in cmd:
			cmd = cmd + ["--meta-out", str(meta)]
		return original(cmd, *args, **kwargs)

	subprocess.run = patched
	try:
		proc, out, calls = _run(tmp_path, description, fixtures, checkout=checkout)
	finally:
		subprocess.run = original
	return proc, out, calls, meta


def test_meta_out_checkout_copy_blob_sha_matches_git(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "docs" / "plans").mkdir(parents=True)
	plan = checkout / "docs" / "plans" / "a-plan.md"
	plan.write_text("# Plan A\nPhase 1 – ü\n", encoding="utf-8")
	proc, out, calls, meta = _run_meta(tmp_path, "- Path: docs/plans/a-plan.md\n", checkout=checkout)
	assert proc.returncode == 0 and calls == [] and out.exists()
	expected = subprocess.run(["git", "hash-object", "--no-filters", str(plan)], capture_output=True, text=True, check=True).stdout.strip()
	assert json.loads(meta.read_text(encoding="utf-8")) == [
		{"path": "docs/plans/a-plan.md", "branch": "", "pr": None, "source": "default", "blob_sha": expected}
	]


def test_meta_out_checkout_copy_still_watches_the_named_branch_or_pr(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "docs" / "plans").mkdir(parents=True)
	plan = checkout / "docs" / "plans" / "a-plan.md"
	plan.write_text("# Plan A\n", encoding="utf-8")
	expected = subprocess.run(["git", "hash-object", "--no-filters", str(plan)], capture_output=True, text=True, check=True).stdout.strip()
	proc, out, calls, meta = _run_meta(tmp_path, "- Path: docs/plans/a-plan.md\n- Branch: plan/fix\n", checkout=checkout)
	assert proc.returncode == 0 and calls == [] and out.exists()
	assert json.loads(meta.read_text(encoding="utf-8")) == [
		{"path": "docs/plans/a-plan.md", "branch": "plan/fix", "pr": None, "source": "branch", "blob_sha": expected}
	]
	open_pr = json.loads(_pr("feature/plan", REPO)["stdout"])
	open_pr.update({"state": "open", "merged_at": None})
	fixtures = {f"repos/{REPO}/pulls/42": {"stdout": json.dumps(open_pr)}}
	proc, out, calls, meta = _run_meta(tmp_path, f"- Path: docs/plans/a-plan.md\n- PR: https://github.com/{REPO}/pull/42\n", fixtures, checkout=checkout)
	assert proc.returncode == 0 and len(calls) == 1
	assert json.loads(meta.read_text(encoding="utf-8")) == [
		{"path": "docs/plans/a-plan.md", "branch": "feature/plan", "pr": 42, "source": "pr_head", "blob_sha": expected}
	]
	# A merged (or closed) plan PR's leftover head branch is stale: keep watching the default copy.
	merged_pr = dict(open_pr, state="closed", merged_at="2026-12-08T06:35:00Z")
	fixtures = {f"repos/{REPO}/pulls/42": {"stdout": json.dumps(merged_pr)}}
	proc, out, calls, meta = _run_meta(tmp_path, f"- Path: docs/plans/a-plan.md\n- PR: https://github.com/{REPO}/pull/42\n", fixtures, checkout=checkout)
	assert proc.returncode == 0 and len(calls) == 1
	assert json.loads(meta.read_text(encoding="utf-8")) == [
		{"path": "docs/plans/a-plan.md", "branch": "", "pr": 42, "source": "default", "blob_sha": expected}
	]


def test_meta_out_uses_contents_api_sha_and_pr_head(tmp_path: Path) -> None:
	sha = "1" * 40
	contents = _contents("C\n")
	body = json.loads(contents["stdout"])
	body["sha"] = sha
	fixtures = {
		f"repos/{REPO}/pulls/42": _pr("feature/plan", REPO),
		_contents_endpoint("docs/c.md", "feature/plan"): {"stdout": json.dumps(body)},
		_contents_endpoint("docs/d.md", "br"): _contents("D\n"),
	}
	description = f"- Path: docs/c.md\n- PR: https://github.com/{REPO}/pull/42\n- Path: docs/d.md\n- Branch: br\n- PR: none\n- Path: docs/missing.md\n- Branch: br\n"
	proc, _out, calls, meta = _run_meta(tmp_path, description, fixtures)
	assert proc.returncode == 0 and len(calls) == 4
	entries = json.loads(meta.read_text(encoding="utf-8"))
	assert entries[0] == {"path": "docs/c.md", "branch": "feature/plan", "pr": 42, "source": "pr_head", "blob_sha": sha}
	# Without an API sha the blob SHA is computed from the decoded bytes.
	import hashlib

	assert entries[1] == {"path": "docs/d.md", "branch": "br", "pr": None, "source": "branch", "blob_sha": hashlib.sha1(b"blob 2\0D\n").hexdigest()}
	assert len(entries) == 2


def test_meta_out_absent_when_nothing_read_and_without_flag(tmp_path: Path) -> None:
	(tmp_path / "referenced_plan_meta.json").write_text("stale", encoding="utf-8")
	proc, out, _calls, meta = _run_meta(tmp_path, "- Path: docs/a.md\n- Branch: b\n")
	assert proc.returncode == 0 and not out.exists() and not meta.exists()
	proc, _out, _calls = _run(tmp_path, "- Path: docs/a.md\n- Branch: b\n", {_contents_endpoint("docs/a.md", "b"): _contents("A")})
	assert not (tmp_path / "referenced_plan_meta.json").exists()
	assert "meta" not in proc.stdout


def test_meta_out_write_failure_fails_open(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "docs").mkdir(parents=True)
	(checkout / "docs" / "a.md").write_text("A\n", encoding="utf-8")
	desc = tmp_path / "d.txt"
	desc.write_text("- Path: docs/a.md\n", encoding="utf-8")
	out = tmp_path / "out.txt"
	proc = subprocess.run(
		[sys.executable, "-B", str(SCRIPT), "--description-file", str(desc), "--repo", REPO, "--checkout", str(checkout), "--out", str(out), "--meta-out", str(tmp_path / "no-such-dir" / "meta.json")],
		capture_output=True, text=True, timeout=60, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
	)
	assert proc.returncode == 0 and out.exists()
	assert f"{PREFIX} outcome=meta_write_failed" in proc.stdout


def test_meta_out_branch_and_merged_pr_keeps_default_copy(tmp_path: Path) -> None:
	# A Branch: line paired with a merged (or closed) same-repo PR is stale too;
	# an open PR keeps the explicit branch, and a failed PR read keeps it (fail open).
	checkout = tmp_path / "checkout"
	(checkout / "docs" / "plans").mkdir(parents=True)
	plan = checkout / "docs" / "plans" / "a-plan.md"
	plan.write_text("# Plan A\n", encoding="utf-8")
	expected = subprocess.run(["git", "hash-object", "--no-filters", str(plan)], capture_output=True, text=True, check=True).stdout.strip()
	desc = f"- Path: docs/plans/a-plan.md\n- Branch: plan/fix\n- PR: https://github.com/{REPO}/pull/42\n"
	base = json.loads(_pr("plan/fix", REPO)["stdout"])
	merged = dict(base, state="closed", merged_at="2026-12-08T06:35:00Z")
	proc, out, calls, meta = _run_meta(tmp_path, desc, {f"repos/{REPO}/pulls/42": {"stdout": json.dumps(merged)}}, checkout=checkout)
	assert proc.returncode == 0 and len(calls) == 1
	assert json.loads(meta.read_text(encoding="utf-8")) == [
		{"path": "docs/plans/a-plan.md", "branch": "", "pr": 42, "source": "default", "blob_sha": expected}
	]
	opened = dict(base, state="open", merged_at=None)
	proc, out, calls, meta = _run_meta(tmp_path, desc, {f"repos/{REPO}/pulls/42": {"stdout": json.dumps(opened)}}, checkout=checkout)
	assert json.loads(meta.read_text(encoding="utf-8"))[0]["branch"] == "plan/fix"
	proc, out, calls, meta = _run_meta(tmp_path, desc, {}, checkout=checkout)
	assert json.loads(meta.read_text(encoding="utf-8"))[0]["source"] == "branch"
