#!/usr/bin/env python3
"""Tests for scripts/acceptance_check.py and its wiring (issue #8427, phase P2
of docs/plans/persistent-unattended-workflows-plan.md)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "acceptance_check.py"
PROMPT = REPO_ROOT / "prompts" / "mode-plan-acceptance.txt"
TEMPLATE = REPO_ROOT / "prompts" / "_templates" / "mode-plan-acceptance.txt"
RUN_PLAN = REPO_ROOT / "scripts" / "run_plan_codex.sh"
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
IMPLEMENT_WF = REPO_ROOT / ".github" / "workflows" / "implement.yml"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import acceptance_check as ac  # noqa: E402

CI_YML = """name: CI
on:
  pull_request:
jobs:
  lint:
    name: Lint code
    runs-on: ubuntu-latest
    steps:
      - name: Not a job
        run: true
  unit:
    runs-on: ubuntu-latest
  caller:
    name: "Release gate"
    uses: ./.github/workflows/reuse.yml
  dyn:
    name: Build ${{ matrix.os }}
"""
DEPLOY_YML = """name: Deploy
on: push
jobs:
  deploy:
    name: Deploy prod
"""


@pytest.fixture()
def repo(tmp_path):
	root = tmp_path / "repo"
	(root / ".github" / "workflows").mkdir(parents=True)
	(root / ".github" / "workflows" / "ci.yml").write_text(CI_YML, encoding="utf-8")
	(root / ".github" / "workflows" / "deploy.yml").write_text(DEPLOY_YML, encoding="utf-8")
	(root / "tests").mkdir()
	(root / "tests" / "test_a.py").write_text("def test_x():\n\tpass\n", encoding="utf-8")
	return root


def _plan(*lines: str, files: tuple[str, ...] = ("scripts/a.py",), pre: str = "") -> str:
	body = "\n".join(lines)
	listed = "\n".join(f"- `{f}`" for f in files)
	return f"Implementation Plan\n{pre}\n## Files likely to change\n{listed}\n\n## Acceptance\n{body}\n\nSTATUS: CLEAR\n"


def _valid_plan() -> str:
	return _plan(
		"ACCEPTANCE: test tests/test_a.py::test_x red-on-base",
		"ACCEPTANCE: check Lint code",
		"ACCEPTANCE: post-merge workflow .github/workflows/deploy.yml job Deploy prod",
	)


# --- validate ------------------------------------------------------------------


def test_valid_done_check(repo):
	result = ac.validate(_valid_plan(), repo)
	assert result["state"] == "valid", result["errors"]
	assert result["tests"] == [{"path": "tests/test_a.py", "name": "test_x", "red_on_base": True}]
	assert result["checks"] == [{"name": "Lint code"}]
	assert result["post_merge"] == {"workflow": ".github/workflows/deploy.yml", "job": "Deploy prod"}
	assert result["source"] == "plan" and result["errors"] == []


def test_post_merge_none_form_and_job_id(repo):
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge none: library only"), repo)
	assert result["state"] == "valid", result["errors"]
	assert result["post_merge"] is None and result["post_merge_none"] == "library only"
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge workflow .github/workflows/deploy.yml job deploy"), repo)
	assert result["state"] == "valid", result["errors"]


@pytest.mark.parametrize("check, ok", [
	("Lint code", True),
	("lint", False),  # an id with a name set is not the check-run name
	("unit", True),
	("Release gate", True),
	("Release gate / build", True),
	("Build ${{ matrix.os }}", False),
	("Nope", False),
	("Not a job", False),
])
def test_check_name_matching(repo, check, ok):
	result = ac.validate(_plan(f"ACCEPTANCE: check {check}", "ACCEPTANCE: post-merge none: n/a"), repo)
	assert (result["state"] == "valid") is ok, result["errors"]
	if not ok:
		assert any(e.startswith(("unknown_check:", "unknown_form:")) for e in result["errors"])


def test_yaml_absent_fallback_matches(repo, monkeypatch):
	monkeypatch.setattr(ac, "yaml", None)
	jobs = ac._workflow_jobs(repo)
	assert jobs[".github/workflows/ci.yml"]["names"] == {"Lint code", "unit", "Release gate"}
	assert jobs[".github/workflows/ci.yml"]["ids"] == {"lint", "unit", "caller", "dyn"}


def test_test_path_listed_only_in_files_section(repo):
	plan = _plan("ACCEPTANCE: test tests/test_new.py", "ACCEPTANCE: post-merge none: n/a", files=("tests/test_new.py",))
	assert ac.validate(plan, repo)["state"] == "valid"
	plan = _plan("ACCEPTANCE: test tests/test_new.py", "ACCEPTANCE: post-merge none: n/a")
	result = ac.validate(plan, repo)
	assert result["state"] == "invalid" and "missing_test_path:tests/test_new.py" in result["errors"]


@pytest.mark.parametrize("path", ["../etc/passwd", "/etc/passwd", "tests/../x.py", "tests\\a.py", "tests//a.py"])
def test_unsafe_test_paths_rejected(repo, path):
	result = ac.validate(_plan(f"ACCEPTANCE: test {path}", "ACCEPTANCE: post-merge none: n/a"), repo)
	assert result["state"] == "invalid"


def test_symlinked_test_path_rejected(repo, tmp_path):
	outside = tmp_path / "outside.py"
	outside.write_text("x", encoding="utf-8")
	(repo / "tests" / "test_link.py").symlink_to(outside)
	result = ac.validate(_plan("ACCEPTANCE: test tests/test_link.py", "ACCEPTANCE: post-merge none: n/a"), repo)
	assert result["state"] == "invalid" and "missing_test_path:tests/test_link.py" in result["errors"]


def test_missing_workflow_and_unknown_job(repo):
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge workflow .github/workflows/none.yml"), repo)
	assert "missing_workflow:.github/workflows/none.yml" in result["errors"]
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge workflow .github/workflows/deploy.yml job ghost"), repo)
	assert "unknown_job:.github/workflows/deploy.yml:ghost" in result["errors"]


def test_counts_and_required_lines(repo):
	tests = [f"ACCEPTANCE: test tests/test_a.py::t{i}" for i in range(11)]
	result = ac.validate(_plan(*tests, "ACCEPTANCE: post-merge none: n/a"), repo)
	assert "too_many_tests" in result["errors"]
	checks = ["ACCEPTANCE: check unit"] * 6
	result = ac.validate(_plan(*checks, "ACCEPTANCE: post-merge none: n/a"), repo)
	assert "too_many_checks" in result["errors"]
	result = ac.validate(_plan("ACCEPTANCE: post-merge none: n/a"), repo)
	assert result["errors"] == ["no_test_or_check"]
	result = ac.validate(_plan("ACCEPTANCE: check unit"), repo)
	assert result["errors"] == ["post_merge_count:0"]
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge none: a", "ACCEPTANCE: post-merge none: b"), repo)
	assert result["errors"] == ["post_merge_count:2"]


def test_unknown_forms_and_bullets(repo):
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge none: n/a", "ACCEPTANCE: deploy it", "ACCEPTANCE: check `x`"), repo)
	assert result["state"] == "invalid" and result["errors"] == ["unknown_form:3", "unknown_form:4"]
	# A bullet is not an ACCEPTANCE line at all.
	assert ac.validate(_plan("- ACCEPTANCE: check unit"), repo)["state"] == "none"


def test_fenced_lines_and_lines_before_the_files_heading_are_ignored(repo):
	fenced = _plan("```", "ACCEPTANCE: check unit", "ACCEPTANCE: post-merge none: n/a", "```")
	assert ac.validate(fenced, repo)["state"] == "none"
	before = _plan(pre="ACCEPTANCE: check unit\nACCEPTANCE: post-merge none: n/a")
	assert ac.validate(before, repo)["state"] == "none"
	assert ac.validate("Implementation Plan\nno heading\nACCEPTANCE: check unit\n", repo)["state"] == "none"


def test_no_lines_gives_none(repo):
	result = ac.validate(_plan("nothing here"), repo)
	assert result == ac._empty()


def test_heal_reproducible_derivation(repo):
	plan = _plan("## Counterfactual check", "HEAL_COUNTERFACTUAL: REPRODUCIBLE: tests/test_a.py::test_x, tests/test_a.py")
	result = ac.validate(plan, repo)
	assert result["state"] == "valid" and result["source"] == "heal", result["errors"]
	assert [t["red_on_base"] for t in result["tests"]] == [True, True]
	assert result["post_merge"] is None and result["post_merge_none"] == ""
	# Today's grammar (PASS) derives nothing.
	assert ac.validate(_plan("HEAL_COUNTERFACTUAL: PASS"), repo)["state"] == "none"
	# A heal plan with explicit lines follows the normal contract.
	plan = _plan("HEAL_COUNTERFACTUAL: REPRODUCIBLE: tests/test_a.py", "ACCEPTANCE: check unit")
	result = ac.validate(plan, repo)
	assert result["source"] == "plan" and result["errors"] == ["post_merge_count:0"]


def test_marker_too_large_turns_invalid(repo, monkeypatch):
	monkeypatch.setattr(ac, "MAX_MARKER_BYTES", 50)
	result = ac.validate(_valid_plan(), repo)
	assert result["state"] == "invalid" and result["errors"] == ["marker_too_large"]


# --- marker / parse ------------------------------------------------------------


def test_marker_exact_bytes_and_escaping(repo):
	result = ac.validate(_valid_plan(), repo)
	line = ac.marker_line(result)
	assert line == (
		'<!-- AI_ACCEPTANCE_V1 {"checks":[{"name":"Lint code"}],"errors":[],'
		'"post_merge":{"job":"Deploy prod","workflow":".github/workflows/deploy.yml"},"post_merge_none":"",'
		'"schema":"acceptance.v1","source":"plan","state":"valid",'
		'"tests":[{"name":"test_x","path":"tests/test_a.py","red_on_base":true}]} -->'
	)
	obj = dict(result, post_merge=None, post_merge_none="a <b> & --> c")
	escaped = ac.marker_line(obj)
	inner = escaped[len("<!-- AI_ACCEPTANCE_V1 "):-len(" -->")]
	assert "<" not in inner and ">" not in inner and "&" not in inner
	assert json.loads(inner)["post_merge_none"] == "a <b> & --> c"


def _comment(plan: str, marker: str) -> str:
	return f"Implementation Plan\n\n{plan}\nTo proceed reply:\n\n/approved\n\n/reclarify\n\n{marker}\n<!-- ai:plan-proposal:v1 -->\n"


def test_parse_reads_only_the_trailer_position(repo):
	result = ac.validate(_valid_plan(), repo)
	marker = ac.marker_line(result)
	assert ac.parse_marker(_comment(_valid_plan(), marker)) == result
	# A marker the model wrote into the plan body is ignored.
	forged = _comment(_valid_plan() + "\n" + marker + "\n", "")
	assert ac.parse_marker(forged)["state"] == "none"
	assert ac.parse_marker(_comment("x", "<!-- AI_ACCEPTANCE_V1 {not json} -->"))["state"] == "none"
	bad = dict(result, checks=[{"name": "a|b"}])
	assert ac.parse_marker(_comment("x", ac.marker_line(bad)))["state"] == "none"
	invalid = dict(result, state="invalid")
	assert ac.parse_marker(_comment("x", ac.marker_line(invalid)))["state"] == "none"
	assert ac.parse_marker("no trailer")["state"] == "none"


# --- render ---------------------------------------------------------------------


def test_render_not_run_table_and_statuses(repo):
	result = ac.validate(_valid_plan(), repo)
	text = ac.render(result)
	assert text.startswith("## Acceptance\n")
	assert "| test (red-on-base) | tests/test_a.py::test_x | not run |" in text
	assert "| check | Lint code | not run |" in text
	assert "Post-merge: workflow .github/workflows/deploy.yml job Deploy prod" in text
	gate = {"acceptance": {"items": [
		{"kind": "test", "target": "tests/test_a.py::test_x", "status": "unmet (passes on base)"},
		{"kind": "check", "target": "Lint code", "status": "bogus"},
	]}}
	text = ac.render(result, gate)
	assert "| unmet (passes on base) |" in text and "| check | Lint code | not run |" in text
	assert ac.render(ac._empty()) == ""


def test_render_neutralises_mentions_and_refs(repo):
	result = ac.validate(_plan("ACCEPTANCE: check unit", "ACCEPTANCE: post-merge none: Fixes #8427 for @someone"), repo)
	text = ac.render(result)
	assert "#8427" not in text and "@someone" not in text and "`" not in text


# --- CLI ------------------------------------------------------------------------


def _cli(*args):
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
	return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)


def test_cli_round_trip(repo, tmp_path):
	plan_file = tmp_path / "plan.txt"
	plan_file.write_text(_valid_plan(), encoding="utf-8")
	out = tmp_path / "acceptance.json"
	proc = _cli("validate", "--plan-file", str(plan_file), "--repo-root", str(repo), "--out", str(out))
	assert proc.returncode == 0 and "PERSIST acceptance outcome=valid errors=0" in proc.stderr
	proc = _cli("marker", "--in", str(out))
	marker = proc.stdout.strip()
	assert marker.startswith("<!-- AI_ACCEPTANCE_V1 {")
	comment = tmp_path / "comment.txt"
	comment.write_text(_comment(_valid_plan(), marker), encoding="utf-8")
	parsed = tmp_path / "parsed.json"
	assert _cli("parse", "--plan-comment-file", str(comment), "--out", str(parsed)).returncode == 0
	proc = _cli("render", "--in", str(parsed))
	assert proc.stdout.startswith("## Acceptance\n")


def test_cli_invalid_prints_no_marker(repo, tmp_path):
	plan_file = tmp_path / "plan.txt"
	plan_file.write_text(_plan("ACCEPTANCE: check Nope"), encoding="utf-8")
	out = tmp_path / "acceptance.json"
	proc = _cli("validate", "--plan-file", str(plan_file), "--repo-root", str(repo), "--out", str(out))
	assert proc.returncode == 0 and "outcome=invalid errors=2" in proc.stderr
	proc = _cli("marker", "--in", str(out))
	assert proc.returncode == 0 and proc.stdout == ""
	proc = _cli("render", "--in", str(out))
	assert proc.returncode == 0 and proc.stdout == ""
	assert _cli("validate", "--plan-file", str(tmp_path / "missing"), "--repo-root", str(repo), "--out", str(out)).returncode == 2


def test_helper_is_ascii_and_executable():
	text = SCRIPT.read_text(encoding="utf-8")
	assert text.isascii() and os.access(SCRIPT, os.X_OK)


# --- wiring -----------------------------------------------------------------------


def _step(text: str, name: str) -> str:
	start = text.index(f"      - name: {name}\n")
	end = text.find("\n      - name: ", start + 1)
	return text[start:end if end != -1 else len(text)]


def test_prompt_template_matches_rendered_copy():
	assert PROMPT.read_bytes() == TEMPLATE.read_bytes()
	text = PROMPT.read_text(encoding="utf-8")
	assert text.startswith("# tier: DEFAULT\n") and text.isascii()
	assert "ACCEPTANCE: test <repo-path>[::<name>] [red-on-base]" in text


def test_run_plan_codex_append_is_switch_gated_and_outside_the_heal_block():
	text = RUN_PLAN.read_text(encoding="utf-8")
	block_start = text.index('if [ "${PERSIST_ACCEPTANCE_ENABLED:-true}" = "true" ]; then')
	heal_start = text.index('if [ "${HEAL_ROUTE:-false}" = true ]; then')
	heal_end = text.index("\nfi\n", heal_start)
	assert block_start > heal_end
	assert text.index("prompts/mode-plan-acceptance.txt") > block_start
	assert "PERSIST acceptance outcome=skipped reason=prompt_absent" in text


def test_workflows_default_the_switch_off():
	for path in (PLAN_WF, IMPLEMENT_WF):
		text = path.read_text(encoding="utf-8")
		assert text.count("PERSIST_ACCEPTANCE_ENABLED: ${{ vars.PERSIST_ACCEPTANCE_ENABLED || 'true' }}") == 1
	assert " attempt_journal.py acceptance_check.py " in IMPLEMENT_WF.read_text(encoding="utf-8")


def test_plan_workflow_wiring():
	text = PLAN_WF.read_text(encoding="utf-8")
	assert "for f in acceptance_check.py targeted_file_context.py; do" in text
	assert "Optional done-check helper ${f} unavailable" in text
	assert "install -m 0644 \"${src}\" prompts/mode-plan-acceptance.txt" in text
	validate = _step(text, "Validate done-check (acceptance)")
	assert "if: env.PERSIST_ACCEPTANCE_ENABLED == 'true' && env.SKIP_PLAN != 'true'" in validate
	assert "continue-on-error: true" in validate
	# Both helpers must be staged: acceptance_check.py imports targeted_file_context.
	assert '[ -f "${SUPPORT_SCRIPTS_DIR:-scripts}/acceptance_check.py" ] && [ -f "${SUPPORT_SCRIPTS_DIR:-scripts}/targeted_file_context.py" ]' in validate
	assert 'echo "PERSIST acceptance outcome=skipped reason=helper_absent"; exit 0;' in validate
	assert text.index("- name: Parse planning output") < text.index("- name: Validate done-check (acceptance)") < text.index("- name: Post implementation plan")
	post = _step(text, "Post implementation plan")
	gate = 'if [ "${PERSIST_ACCEPTANCE_ENABLED:-true}" = true ] && [ -s "${RUNTIME_DIR}/acceptance_marker.txt" ]; then cat'
	assert post.index(gate) < post.index('echo "<!-- ai:plan-proposal:v1 -->"')
	journal = _step(text, "Record attempt journal entry (plan)")
	assert '--acceptance-file "${RUNTIME_DIR}/acceptance.json"' in journal
	assert 'if [ "${PERSIST_ACCEPTANCE_ENABLED:-true}" = true ]' in journal


def test_implement_pr_body_is_switch_gated():
	text = IMPLEMENT_WF.read_text(encoding="utf-8")
	start = text.index("# Done-check (issue #8427, P2): the trailer marker")
	block = text[start:text.index("printf '%s\\n\\n' \"${PR_TITLE}\"", start)]
	# P3 (repair loop) widens the switch; with both switches off the section is skipped.
	assert 'if { [ "${PERSIST_ACCEPTANCE_ENABLED:-true}" = true ] || [ "${PERSIST_REPAIR_LOOP_ENABLED:-true}" = true ]; } && [ -s "${PLAN_FILE:-}" ]; then' in block
	assert "parse --plan-comment-file" in block and "render --in" in block
	assert text.index('cat "${GATE_SUMMARY}"') < start < text.index("lint_pr_body_auto_close.py\" \\\n            --pr-body-file")


def _post_brace_group() -> str:
	post = _step(PLAN_WF.read_text(encoding="utf-8"), "Post implementation plan")
	match = re.search(r"\n( +)\{\n.*?\n\1\} > \"\$\{PLAN_COMMENT_FILE\}\"\n", post, re.S)
	assert match
	return textwrap.dedent(match.group(0))


@pytest.mark.parametrize("switch", [None, "false", "true"])
def test_post_comment_is_byte_identical_with_the_switch_off(tmp_path, switch):
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	(runtime / "acceptance_marker.txt").write_text("<!-- AI_ACCEPTANCE_V1 {} -->\n", encoding="utf-8")
	codex = tmp_path / "codex_output.txt"
	codex.write_text("PLAN BODY\n", encoding="utf-8")
	comment = tmp_path / "comment.txt"
	env = {k: v for k, v in os.environ.items() if k != "PERSIST_ACCEPTANCE_ENABLED"}
	env.update({"RUNTIME_DIR": str(runtime), "CODEX_OUTPUT_FILE": str(codex), "PLAN_COMMENT_FILE": str(comment)})
	if switch is not None:
		env["PERSIST_ACCEPTANCE_ENABLED"] = switch
	proc = subprocess.run(["bash", "-euo", "pipefail", "-c", _post_brace_group()], env=env, capture_output=True, text=True, timeout=30)
	assert proc.returncode == 0, proc.stderr
	expected = (
		"Implementation Plan\n\nPLAN BODY\n\nTo proceed reply:\n\n/approved\n\n"
		"To restart clarification reply:\n\n/reclarify\n\n"
	)
	# Issue #11298: unset means on.
	if switch in ("true", None):
		expected += "<!-- AI_ACCEPTANCE_V1 {} -->\n"
	expected += "<!-- ai:plan-proposal:v1 -->\n"
	assert comment.read_text(encoding="utf-8") == expected


# --- Repair loop (issue #8427, P3) -------------------------------------------

P3_DONE_CHECK = {
	"schema": "acceptance.v1", "state": "valid", "source": "plan", "errors": [],
	"tests": [
		{"path": "tests/test_a.py", "name": "test_x", "red_on_base": False},
		{"path": "tests/test_b.py", "name": "", "red_on_base": True},
		{"path": "tests/test_c.py", "name": "", "red_on_base": True},
		{"path": "tests/test_d.py", "name": "", "red_on_base": True},
		{"path": "tests/test_e.py", "name": "", "red_on_base": False},
	],
	"checks": [{"name": "CI"}], "post_merge": None, "post_merge_none": "library change only",
}


def test_gate_files_lists_every_test_and_the_red_on_base_ones(tmp_path):
	src = tmp_path / "acceptance.json"
	src.write_text(json.dumps(P3_DONE_CHECK), encoding="utf-8")
	tests, base = tmp_path / "tests.txt", tmp_path / "base.txt"
	proc = subprocess.run([sys.executable, str(SCRIPT), "gate-files", "--in", str(src), "--tests-out", str(tests), "--baseline-out", str(base)],
		capture_output=True, text=True, check=True)
	assert proc.stdout.strip() == "5"
	assert tests.read_text(encoding="utf-8").splitlines() == ["tests/test_a.py::test_x", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py", "tests/test_e.py"]
	assert base.read_text(encoding="utf-8").splitlines() == ["tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
	src.write_text(json.dumps(dict(P3_DONE_CHECK, state="invalid")), encoding="utf-8")
	proc = subprocess.run([sys.executable, str(SCRIPT), "gate-files", "--in", str(src), "--tests-out", str(tests), "--baseline-out", str(base)],
		capture_output=True, text=True, check=True)
	assert proc.stdout.strip() == "0" and tests.read_text(encoding="utf-8") == "" and base.read_text(encoding="utf-8") == ""


def test_gate_result_status_table_and_extra_unmet():
	gate = {
		"failures": [{"test": "tests/test_a.py", "file": "tests/test_a.py"}],
		"acceptance": {
			"tests/test_a.py::test_x": {"head": "fail", "base": "not_run"},
			"tests/test_b.py": {"head": "pass", "base": "fail"},
			"tests/test_c.py": {"head": "pass", "base": "pass"},
			"tests/test_d.py": {"head": "pass", "base": "not_run", "base_reason": "absent_on_base"},
			"tests/test_e.py": {"head": "unverified", "base": "not_run"},
		},
	}
	scored = ac.gate_result(P3_DONE_CHECK, gate)
	statuses = {(i["kind"], i["target"]): i["status"] for i in scored["acceptance"]["items"]}
	assert statuses == {
		("test", "tests/test_a.py::test_x"): "unmet",
		("test", "tests/test_b.py"): "met",
		("test", "tests/test_c.py"): "unmet (passes on base)",
		("test", "tests/test_d.py"): "met",
		("test", "tests/test_e.py"): "not run",
		("check", "CI"): "not run",
	}
	# test_a's file is already a failure this change caused, and test_c's
	# "passes on base" comes from the merge-base, which no repair can change.
	assert scored["state"] == "unmet" and scored["unmet_count"] == 2 and scored["extra_unmet"] == 0
	assert ac.gate_result(P3_DONE_CHECK, dict(gate, failures=[]))["extra_unmet"] == 1
	assert ac.gate_result(P3_DONE_CHECK, {})["state"] == "not_run"
	assert ac.gate_result(dict(P3_DONE_CHECK, state="invalid"), gate)["state"] == "none"
	met = {"acceptance": {t: {"head": "pass", "base": "fail"} for t in ("tests/test_a.py::test_x", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py", "tests/test_e.py")}}
	assert ac.gate_result(P3_DONE_CHECK, met)["state"] == "met"


def test_gate_result_cli_feeds_render(tmp_path):
	src, gate, out = tmp_path / "a.json", tmp_path / "result.json", tmp_path / "acceptance_result.json"
	src.write_text(json.dumps(P3_DONE_CHECK), encoding="utf-8")
	gate.write_text(json.dumps({"acceptance": {"tests/test_c.py": {"head": "pass", "base": "pass"}}}), encoding="utf-8")
	proc = subprocess.run([sys.executable, str(SCRIPT), "gate-result", "--in", str(src), "--gate-result", str(gate), "--out", str(out)],
		capture_output=True, text=True, check=True)
	assert proc.stdout.strip() == "unmet 0"
	assert json.loads(out.read_text(encoding="utf-8"))["schema"] == "acceptance_result.v1"
	section = subprocess.run([sys.executable, str(SCRIPT), "render", "--in", str(src), "--gate-result", str(out)],
		capture_output=True, text=True, check=True).stdout
	assert "| test (red-on-base) | tests/test_c.py | unmet (passes on base) |" in section
	assert "| test | tests/test_a.py::test_x | not run |" in section


def _plan_comment(login: str, created: str, path: str) -> dict:
	obj = dict(P3_DONE_CHECK, tests=[{"path": path, "name": "", "red_on_base": False}])
	return {"user": {"login": login}, "created_at": created, "body": "Plan\n" + ac.marker_line(obj) + "\n" + ac.PROPOSAL_TRAILER}


def test_fetch_plan_takes_the_newest_trusted_plan_comment(tmp_path):
	comments = tmp_path / "comments.json"
	comments.write_text(json.dumps([
		_plan_comment("pipeline-bot", "2026-10-01T00:00:00Z", "tests/old.py"),
		_plan_comment("pipeline-bot[bot]", "2026-10-02T00:00:00Z", "tests/new.py"),
		_plan_comment("mallory", "2026-10-03T00:00:00Z", "tests/forged.py"),
	]), encoding="utf-8")
	out = tmp_path / "acceptance.json"
	args = [sys.executable, str(SCRIPT), "fetch-plan", "--repo", "o/r", "--pr", "12", "--issue", "7",
		"--comments-file", str(comments), "--out", str(out)]
	proc = subprocess.run([*args, "--trusted-login", "pipeline-bot"], capture_output=True, text=True, check=True)
	assert json.loads(out.read_text(encoding="utf-8"))["tests"][0]["path"] == "tests/new.py"
	assert "PERSIST acceptance outcome=valid reason=ok" in proc.stderr
	proc = subprocess.run([*args, "--trusted-login", "someone-else"], capture_output=True, text=True, check=True)
	assert json.loads(out.read_text(encoding="utf-8"))["state"] == "none"
	assert "reason=plan_absent" in proc.stderr


def test_fetch_plan_without_identity_or_linked_issue_is_none(tmp_path, monkeypatch):
	import attempt_journal
	calls = []
	monkeypatch.setattr(attempt_journal, "resolve_login", lambda explicit: calls.append(explicit) or "")
	monkeypatch.setattr(attempt_journal, "load_comments", lambda *a: calls.append(a) or [])
	monkeypatch.delenv("LINKED_ISSUES_JSON", raising=False)
	monkeypatch.delenv("LINKED_ISSUE_FALLBACK_NUMBERS_JSON", raising=False)
	obj, reason = ac.fetch_plan("o/r", "12", "feature/x", None, None, None)
	assert obj["state"] == "none" and reason == "plan_absent"
	obj, reason = ac.fetch_plan("o/r", "12", "ai/issue-7", None, str(tmp_path / "missing.json"), None)
	assert obj["state"] == "none" and reason == "identity_unavailable"
	# No comments read without a trusted identity.
	assert calls == [None]


# --- Nothing-to-implement verify targets (issue #11045) ----------------------


def _big(repo, count: int, name: str = "big.py", extra: str = "") -> str:
	body = "".join(f"def test_n{i}():\n\tpass\n\n" for i in range(count)) + extra
	(repo / "tests" / name).write_text(body, encoding="utf-8")
	return f"tests/{name}"


def _accept(*targets: str) -> str:
	return _plan(*[f"ACCEPTANCE: test {t}" for t in targets], "ACCEPTANCE: post-merge none: n/a")


def test_verify_targets_narrows_whole_file_to_issue_named_node_ids(repo):
	big = _big(repo, 400, extra="class TestK:\n\tdef test_m(self):\n\t\tpass\n")
	for body in (
		f"Covered by `{big}::test_n1`.",
		f"Run {big} - test_n1 already passes.",
		f"{big} test_n1 and {big}::test_n1 again",
	):
		result = ac.verify_targets("no acceptance\n", body, repo, max_file_tests=300)
		assert result["tests"] == [f"{big}::test_n1"], body
		assert result["targets"] == "node" and result["skipped_large"] == [] and result["source"] == "issue"
	# Class methods and parametrized ids; first-seen order, no duplicates.
	body = f"{big}::TestK::test_m and {big}::test_n2[a-1] and {big}::test_n2[a-1]"
	assert ac.verify_targets("x\n", body, repo)["tests"] == [f"{big}::TestK::test_m", f"{big}::test_n2[a-1]"]
	# The plan's own node id drops the whole file.
	result = ac.verify_targets(_accept(big, f"{big}::test_n3"), "", repo, max_file_tests=300)
	assert result["tests"] == [f"{big}::test_n3"] and result["targets"] == "node"


def test_verify_targets_ignores_unknown_and_foreign_names(repo):
	big = _big(repo, 5)
	other = _big(repo, 5, name="other.py")
	# Unknown names, names on lines without the path, names in other paths'
	# node ids and URL tails are dropped; the file stays whole.
	body = "\n".join([
		f"{big}::test_missing",
		f"{big} test_ghost",
		"test_n1 on a line without the path",
		f"{big} and {other}::test_n2",
		f"{big} https://x.invalid/a/test_n3",
		f"{big} mod.test_n4",
	])
	result = ac.verify_targets("x\n", body, repo)
	# `big` stays whole; `other` is narrowed to the name its own node id gives.
	assert result["tests"] == [big, f"{other}::test_n2"] and result["targets"] == "file"


def test_verify_targets_bare_name_on_multi_file_line_keeps_files_whole(repo):
	a = _big(repo, 5, name="a.py")
	b = _big(repo, 5, name="b.py")
	# `test_n1` exists in both files; the line cannot say which one it means.
	result = ac.verify_targets(_accept(a, b), f"{a} and {b}: test_n1 passes", repo)
	assert result["tests"] == [a, b] and result["targets"] == "file"
	# On its own line next to one file, the bare name still narrows that file.
	result = ac.verify_targets(_accept(a, b), f"{a} and {b}\n{a}: test_n1 passes", repo)
	assert result["tests"] == [f"{a}::test_n1", b]


def test_verify_targets_file_name_token_is_not_a_bare_name(repo):
	big = _big(repo, 5, name="test_big.py", extra="def test_big():\n\tpass\n")
	# `test_big.py` is a file name, not the function `test_big`.
	result = ac.verify_targets(_accept(big), f"{big} (see test_big.py)", repo)
	assert result["tests"] == [big] and result["targets"] == "file"
	# A sentence-ending bare name still narrows.
	result = ac.verify_targets(_accept(big), f"{big}: covered by test_big.", repo)
	assert result["tests"] == [f"{big}::test_big"]


def test_verify_targets_skips_large_unnamed_file(repo):
	big = _big(repo, 400)
	result = ac.verify_targets(_accept(big), "", repo, max_file_tests=300)
	assert result["tests"] == [] and result["skipped_large"] == [big] and result["targets"] == "none"
	result = ac.verify_targets(_accept("tests/test_a.py", big), "", repo, max_file_tests=300)
	assert result["tests"] == ["tests/test_a.py"] and result["skipped_large"] == [big] and result["targets"] == "file"
	# Class methods count toward the cap.
	cls = "class TestBig:\n" + "".join(f"\tdef test_m{i}(self):\n\t\tpass\n" for i in range(5))
	(repo / "tests" / "cls.py").write_text(cls, encoding="utf-8")
	assert ac.verify_targets(_accept("tests/cls.py"), "", repo, max_file_tests=4)["skipped_large"] == ["tests/cls.py"]
	assert ac.verify_targets(_accept("tests/cls.py"), "", repo, max_file_tests=5)["skipped_large"] == []


def test_verify_targets_keeps_small_whole_file(repo):
	small = _big(repo, 5)
	result = ac.verify_targets(_accept(small), "", repo, max_file_tests=300)
	assert result == {
		"schema": "plan_verify_targets.v1", "source": "plan", "tests": [small],
		"targets": "file", "skipped_large": [],
	}


def test_verify_targets_no_cap_and_unparsable_files_run_whole(repo):
	big = _big(repo, 400)
	assert ac.verify_targets(_accept(big), "", repo)["tests"] == [big]
	assert ac.verify_targets(_accept(big), "", repo, max_file_tests=0)["tests"] == [big]
	broken = repo / "tests" / "broken.py"
	broken.write_text("def test_x(:\n" + "def test_y():\n\tpass\n" * 400, encoding="utf-8")
	result = ac.verify_targets(_accept("tests/broken.py"), "tests/broken.py test_y", repo, max_file_tests=1)
	assert result["tests"] == ["tests/broken.py"] and result["skipped_large"] == []


def test_verify_targets_too_many_names_keeps_the_file(repo):
	big = _big(repo, 400)
	names = " ".join(f"test_n{i}" for i in range(21))
	result = ac.verify_targets("x\n", f"{big} {names}", repo, max_file_tests=300)
	assert result["tests"] == [] and result["skipped_large"] == [big]
	names = " ".join(f"test_n{i}" for i in range(20))
	assert len(ac.verify_targets("x\n", f"{big} {names}", repo, max_file_tests=300)["tests"]) == 20


def test_verify_targets_cli_max_file_tests(repo, tmp_path):
	big = _big(repo, 400)
	plan_file = tmp_path / "plan.txt"
	plan_file.write_text(_accept(big), encoding="utf-8")
	issue = tmp_path / "issue.json"
	issue.write_text(json.dumps({"body": ""}), encoding="utf-8")
	out = tmp_path / "out.json"
	base = ["verify-targets", "--plan-file", str(plan_file), "--issue-json", str(issue), "--repo-root", str(repo), "--out", str(out)]
	assert _cli(*base, "--max-file-tests", "300").returncode == 0
	assert json.loads(out.read_text(encoding="utf-8"))["skipped_large"] == [big]
	assert _cli(*base).returncode == 0
	assert json.loads(out.read_text(encoding="utf-8"))["tests"] == [big]
