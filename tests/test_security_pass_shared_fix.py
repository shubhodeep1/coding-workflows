"""Contract tests for the security-pass shared-fix scope (plan D1).

`create_security_pass_fix_issue` in scripts/orchestrate_poll_process.sh must
tell the implementer to fix only the lines the project wrote and to list
instances in pre-existing code under `Pre-existing instances` in the PR body,
instead of sweeping sibling code paths (which edited shared code and caused
cross-project conflicts). Pre-existing-line findings stay advisory through
line ownership (`security_pass_record_line_ownership_advisories`).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POLLER_PATH = ROOT / "scripts" / "orchestrate_poll_process.sh"
FIXUP_FUNCTION_NAME = "create_security_pass_fix_issue"
FIXUP_TABLE_ROW = "| F-1 | high | scripts/x.sh:10 | Unquoted variable expansion. |"


def _poller_function_text(name: str) -> str:
	text = POLLER_PATH.read_text(encoding="utf-8")
	match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
	assert match, f"{name} not found in {POLLER_PATH}"
	return match.group(0)


def _fixup_function_text() -> str:
	return _poller_function_text(FIXUP_FUNCTION_NAME)


def _render_fixup_body(tmp_path: Path) -> str:
	function_text = _fixup_function_text()
	heredoc_match = re.search(r"<<'PY'\n(.*?)\nPY\n", function_text, re.DOTALL)
	assert heredoc_match, "fix-up body heredoc not found"
	table_path = tmp_path / "findings_table.md"
	table_path.write_text(
		"| ID | Severity | Location | Finding |\n|---|---|---|---|\n" + FIXUP_TABLE_ROW + "\n",
		encoding="utf-8",
	)
	out_path = tmp_path / "body.md"
	env = dict(os.environ)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	subprocess.run(
		[
			sys.executable,
			"-",
			str(table_path),
			str(out_path),
			"11872",
			"orchestrator/project-11872",
			"security-pass-fix-cycle-1",
		],
		input=heredoc_match.group(1) + "\n",
		text=True,
		check=True,
		env=env,
	)
	return out_path.read_text(encoding="utf-8")


def test_fixup_body_scopes_fix_to_project_lines(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	assert "Fix the defect on the lines this project wrote." in body
	assert (
		"If the same defect class exists in code the project did not write and no row in the table cites it, do not edit it"
		in body
	)


def test_fixup_body_keeps_table_rows_on_pre_existing_lines_fixable(tmp_path: Path) -> None:
	# scripts/security_audit.sh deletion_block_reason keeps a pre-existing-line
	# finding blocking when the project added lines in the cited file, so the
	# body must not forbid fixing a row the table cites.
	body = _render_fixup_body(tmp_path)
	assert "Fix every row in the table below, also a row whose cited line predates the project" in body


def test_fixup_body_lists_pre_existing_instances_in_pr_body(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	assert "list it under `Pre-existing instances` in the PR body" in body


def test_fixup_body_drops_sibling_sweep_sentence(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	function_text = _fixup_function_text()
	for phrase in (
		"sibling code paths",
		"re-opens the loop",
		"Fix every instance of each finding's defect class",
	):
		assert phrase not in body
		assert phrase not in function_text
	for stale_test in ("test_security_audit_prompt_policy.py", "test_orchestrate_poll_process.py"):
		stale_text = (ROOT / "tests" / stale_test).read_text(encoding="utf-8")
		assert "Fix every instance of each finding's defect class" not in stale_text


def test_fixup_body_keeps_markers_and_policy(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	lines = body.rstrip("\n").split("\n")
	assert lines[0] == "Refs #11872"
	assert "### Mitigation policy" in body
	assert "HUMAN GATE REQUIRED:" in body
	assert FIXUP_TABLE_ROW in lines
	assert "- Tracking issue: #11872" in lines
	assert "- Integration branch: `orchestrator/project-11872`" in lines
	assert "- Local ID: `security-pass-fix-cycle-1`" in lines
	assert "- Priority: 1" in lines
	assert lines[-1] == "- Managed by: AI Orchestrator"


def test_line_ownership_advisories_stay_non_blocking() -> None:
	text = POLLER_PATH.read_text(encoding="utf-8")
	assert re.search(r"^security_pass_record_line_ownership_advisories\(\) \{$", text, re.MULTILINE)
	header_match = re.search(
		r"^# security_pass_record_line_ownership_advisories .*?^security_pass_record_line_ownership_advisories\(\) \{$",
		text,
		re.MULTILINE | re.DOTALL,
	)
	assert header_match, "line-ownership advisory header comment not found"
	assert "never gate the pass" in header_match.group(0)


# --- Shared default-branch fixes (Refs #11872, plan D1 items 2-3) -----------

import json  # noqa: E402

SHARED_FIX_FUNCTIONS = (
	"security_pass_prose",
	"security_pass_record_waivers",
	"security_pass_mark_followup_merge_checked",
	"security_pass_shared_fix_py",
	"security_pass_shared_fix_identity",
	"_security_pass_shared_fix_listing",
	"_security_pass_shared_fix_settle",
	"security_pass_file_shared_fix",
	"security_pass_retry_shared_fix_followups",
	"security_pass_record_line_ownership_advisories",
)

SHARED_FIX_STUBS = r'''
_SECURITY_PASS_SHARED_FIX_LISTING_STATE="unset"
_SECURITY_PASS_SHARED_FIX_LISTING_JSON='[]'
SECURITY_PASS_SHARED_FIX_RUN_KEYS='[]'
SECURITY_PASS_SHARED_FIX_ISSUE_NUMBER=""
SECURITY_PASS_SHARED_FIX_OUTCOME=""
gh_retry_to_file() {
  local out="$1"; shift
  echo "LISTING $*" >> "${FAKE_CALLS}"
  [ "${FAKE_LISTING_FAIL:-false}" = "true" ] && return 1
  cat "${FAKE_LISTING_FILE}" > "${out}"
}
gh() {
  echo "GH $*" >> "${FAKE_CALLS}"
  if [ "$1" = "issue" ] && [ "$2" = "create" ]; then
    local n prev="" a
    n=$(( $(cat "${FAKE_COUNTER}") + 1 ))
    echo "${n}" > "${FAKE_COUNTER}"
    for a in "$@"; do
      [ "${prev}" = "--body-file" ] && cp "${a}" "${FAKE_BODIES}/${n}.md"
      prev="${a}"
    done
    echo "https://github.com/owner/repo/issues/${n}"
  fi
}
post_issue_comment_json() {
  echo "COMMENT $1" >> "${FAKE_CALLS}"
  printf '%s' "$2" > "${FAKE_BODIES}/comment_$1_${TRACKING_NUM}.md"
}
ensure_label_exists() { :; }
engine_label_create_args() { :; }
release_priority_label_create_args() { :; }
unblock_trusted_login() { printf 'orch-bot'; }
post_tracking_comment() { printf '%s\n' "$1" >> "${FAKE_TRACKING_COMMENTS}"; }
post_state_comment() { :; }
create_security_pass_advisory_followup() { echo "LEGACY_CREATE $1" >> "${FAKE_CALLS}"; SECURITY_PASS_ADVISORY_ISSUE_NUMBER=""; }
'''


def _scratch_env() -> dict[str, str]:
	drop = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
	return {k: v for k, v in os.environ.items() if k not in drop}


def _git(repo: Path, *args: str) -> str:
	identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
	return subprocess.run(["git", *identity, *args], cwd=repo, env=_scratch_env(), check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
	if not (repo / ".git").exists():
		repo.mkdir(parents=True, exist_ok=True)
		_git(repo, "init", "-q", "-b", "main")
	for name, content in files.items():
		path = repo / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(content, encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-q", "-m", "c")
	return _git(repo, "rev-parse", "HEAD")


SHELL_TOOL = 'helper() {\n  local x="$1"\n  echo "$x"\n  eval "$x"\n}\n'


def _finding(line: int, file: str = "scripts/tool.sh", finding_id: str = "SEC-PRE-1", category: str = "A03:2021 - Injection") -> dict:
	return {
		"finding_id": finding_id,
		"file": file,
		"line": line,
		"owasp_or_stride_category": category,
		"severity": "high",
		"confidence": 9,
		"exploit_scenario": "Attacker-controlled input reaches eval.",
		"recommendation": "Do not eval input.",
	}


class _Harness:
	def __init__(self, tmp_path: Path, repo: Path) -> None:
		self.tmp = tmp_path
		self.repo = repo
		self.runtime = tmp_path / "runtime"
		self.bodies = tmp_path / "bodies"
		for path in (self.runtime, self.bodies):
			path.mkdir(exist_ok=True)
		self.calls = tmp_path / "calls.log"
		self.counter = tmp_path / "counter"
		self.counter.write_text("500\n", encoding="utf-8")
		self.listing = tmp_path / "listing.json"
		self.listing.write_text("[]\n", encoding="utf-8")
		self.tracking_comments = tmp_path / "tracking_comments.md"

	def run(self, body: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
		functions = "\n".join(_poller_function_text(name) for name in SHARED_FIX_FUNCTIONS)
		script = "set -euo pipefail\n" + functions + SHARED_FIX_STUBS + body
		run_env = _scratch_env()
		run_env.update(
			{
				"PYTHONDONTWRITEBYTECODE": "1",
				"RUNTIME_DIR": str(self.runtime),
				"GITHUB_REPOSITORY": "owner/repo",
				"FAKE_CALLS": str(self.calls),
				"FAKE_COUNTER": str(self.counter),
				"FAKE_BODIES": str(self.bodies),
				"FAKE_LISTING_FILE": str(self.listing),
				"FAKE_TRACKING_COMMENTS": str(self.tracking_comments),
				"SECURITY_PASS_SHARED_FIX_IMMEDIATE": "true",
				"SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED": "true",
			}
		)
		run_env.update(env or {})
		result = subprocess.run(["bash", "-c", script], cwd=self.repo, env=run_env, capture_output=True, text=True, timeout=120, check=False)
		assert result.returncode == 0, result.stdout + result.stderr
		return result

	def calls_text(self) -> str:
		return self.calls.read_text(encoding="utf-8") if self.calls.exists() else ""

	def identity(self, finding: dict, head: str) -> dict:
		finding_file = self.tmp / "identity_finding.json"
		finding_file.write_text(json.dumps(finding), encoding="utf-8")
		result = self.run(f'security_pass_shared_fix_identity "$(cat {finding_file})" "{head}"\n')
		return json.loads(result.stdout.strip().splitlines()[-1])

	def state(self, name: str, payload: dict | None = None) -> Path:
		path = self.tmp / name
		if payload is not None:
			path.write_text(json.dumps(payload), encoding="utf-8")
		return path


def _shared_fix_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("SECURITY_PASS_SHARED_FIX ")]


def test_shared_fix_key_is_stable_across_line_shifts_in_same_symbol(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head1 = _commit(repo, {"scripts/tool.sh": "#!/bin/bash\n" + SHELL_TOOL})
	head2 = _commit(repo, {"scripts/tool.sh": "#!/bin/bash\n" + "# shifted\n" * 70 + SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	first = harness.identity(_finding(5), head1)
	shifted = harness.identity(_finding(75) | {"file": "./scripts/tool.sh", "owasp_or_stride_category": "a03 injection"}, head2)
	assert first["symbol"] == "helper"
	assert first["anchor"] == "symbol:helper"
	assert first["defect_class"] == "owasp:a03"
	assert first["file"] == "scripts/tool.sh"
	assert re.fullmatch(r"[0-9a-f]{64}", first["key"])
	assert shifted["key"] == first["key"]
	# A different defect class in the same symbol is a different key.
	assert harness.identity(_finding(5, category="Tampering"), head1)["defect_class"] == "stride:tampering"
	assert harness.identity(_finding(5, category="Tampering"), head1)["key"] != first["key"]


def test_shared_fix_key_falls_back_to_line_bucket_without_symbol(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head = _commit(repo, {"config/app.conf": "".join(f"key_{n} = value\n" for n in range(1, 101))})
	harness = _Harness(tmp_path, repo)
	line10 = harness.identity(_finding(10, file="config/app.conf"), head)
	line40 = harness.identity(_finding(40, file="config/app.conf"), head)
	line60 = harness.identity(_finding(60, file="config/app.conf"), head)
	assert line10["symbol"] == "" and line10["anchor"] == "lines:0"
	assert line10["key"] == line40["key"]
	assert line60["anchor"] == "lines:1" and line60["key"] != line10["key"]
	# An unreadable head drops to the same bucket key.
	assert harness.identity(_finding(10, file="config/app.conf"), "0" * 40)["key"] == line10["key"]


def test_shared_fix_key_qualifies_python_methods_with_their_class(tmp_path: Path) -> None:
	"""Same-named methods of different classes must not share a key."""
	source = (
		"def run(x):\n"
		"    return eval(x)\n"
		"\n"
		"class A:\n"
		"    def run(self, x):\n"
		"        return eval(x)\n"
		"\n"
		"class B:\n"
		"    @staticmethod\n"
		"    def run(x):\n"
		"        def inner():\n"
		"            return eval(x)\n"
		"        return eval(x)\n"
	)
	repo = tmp_path / "repo"
	head = _commit(repo, {"app/svc.py": source})
	harness = _Harness(tmp_path, repo)
	top = harness.identity(_finding(2, file="app/svc.py"), head)
	in_a = harness.identity(_finding(6, file="app/svc.py"), head)
	in_b = harness.identity(_finding(13, file="app/svc.py"), head)
	nested = harness.identity(_finding(12, file="app/svc.py"), head)
	assert top["symbol"] == "run"
	assert in_a["symbol"] == "A.run"
	assert in_b["symbol"] == "B.run"
	assert nested["symbol"] == "B.run.inner"
	assert len({top["key"], in_a["key"], in_b["key"], nested["key"]}) == 4
	# The cited header line itself is qualified the same way.
	assert harness.identity(_finding(5, file="app/svc.py"), head)["key"] == in_a["key"]


def test_shared_fix_key_never_bare_when_class_header_is_beyond_scan_window(tmp_path: Path) -> None:
	"""A class header more than 400 lines above must not yield a bare `run`."""
	source = (
		"def run(x):\n"
		"    return eval(x)\n"
		"\n"
		"class Big:\n"
		"    def pad(self):\n"
		+ "        x = 1\n" * 450
		+ "    def run(self, x):\n"
		"        return eval(x)\n"
	)
	cited = source.count("\n")
	repo = tmp_path / "repo"
	head = _commit(repo, {"app/big.py": source})
	harness = _Harness(tmp_path, repo)
	top = harness.identity(_finding(2, file="app/big.py"), head)
	far = harness.identity(_finding(cited, file="app/big.py"), head)
	assert top["symbol"] == "run"
	assert far["symbol"] == "" and far["anchor"] == f"lines:{cited // 50}"
	assert far["key"] != top["key"]
	# A real top-level boundary within the window keeps the name found.
	near = "x = 0\n" * 420 + "if True:\n    def run(x):\n        return eval(x)\n"
	head = _commit(repo, {"app/near.py": near})
	assert harness.identity(_finding(423, file="app/near.py"), head)["symbol"] == "run"


def test_shared_fix_key_never_bare_when_flush_left_string_cuts_the_scope_walk(tmp_path: Path) -> None:
	"""Flush-left text inside a triple-quoted string is not a top-level boundary."""
	in_window = (
		"def run(x):\n"
		"    return eval(x)\n"
		"\n"
		"class A:\n"
		"    def helper(self):\n"
		'        return """\n'
		"SELECT *\n"
		"FROM t\n"
		'"""\n'
		"\n"
		"    def run(self, x):\n"
		"        return eval(x)\n"
	)
	beyond_window = (
		"def run(x):\n"
		"    return eval(x)\n"
		"\n"
		"class Big:\n"
		"    def pad(self):\n"
		+ "        x = 1\n" * 450
		+ "    def sql(self):\n"
		"        return '''\n"
		"SELECT 1\n"
		"'''\n"
		"    def run(self, x):\n"
		"        return eval(x)\n"
	)
	repo = tmp_path / "repo"
	head = _commit(repo, {"app/a.py": in_window, "app/big.py": beyond_window})
	harness = _Harness(tmp_path, repo)
	for path, source in (("app/a.py", in_window), ("app/big.py", beyond_window)):
		cited = source.count("\n")
		top = harness.identity(_finding(2, file=path), head)
		method = harness.identity(_finding(cited, file=path), head)
		assert top["symbol"] == "run", path
		assert method["symbol"] == "" and method["anchor"] == f"lines:{cited // 50}", path
		assert method["key"] != top["key"], path



def test_shared_fix_key_never_bare_when_stray_quote_token_or_bracket_precedes_the_stop(tmp_path: Path) -> None:
	"""A triple quote in a comment or one-line literal, or a flush-left bracket
	continuation, must never make a method keep its bare name."""
	tail = ["", "    def run(self, x):", "        return eval(x)"]
	head_lines = ["def run(x):", "    return eval(x)", "", "class A:"]
	sql = ["    def helper(self):", '        return """', "SELECT *", '"""']
	cases = {
		"app/comment.py": head_lines + ['    # note: """'] + sql + tail,
		"app/literal.py": head_lines + ["    DELIM = '\"\"\"'"] + sql + tail,
		"app/bracket.py": head_lines + ["    VALUES = [", "1,", "    ]"] + tail,
	}
	broken = head_lines + tail[1:] + ['x = """unterminated']
	# A `def` line inside a method docstring, and a flush-left `def run` inside
	# a module-level template string, are not scopes.
	docdef = head_lines + ["    def method(self):", '        """Example:', "    def fake(self):", "        return eval(x)", '        """', "        return 1"]
	template = ['TEMPLATE = """', "def run(x):", "    return eval(x)", '"""', ""] + ["def run(x):", "    return eval(x)"]
	extra = {"app/broken.py": broken, "app/docdef.py": docdef, "app/template.py": template}
	repo = tmp_path / "repo"
	head = _commit(repo, {path: "\n".join(lines) + "\n" for path, lines in {**cases, **extra}.items()})
	harness = _Harness(tmp_path, repo)
	for path, lines in cases.items():
		cited = lines.index("        return eval(x)", 2) + 1
		top = harness.identity(_finding(2, file=path), head)
		method = harness.identity(_finding(cited, file=path), head)
		assert top["symbol"] == "run", path
		assert method["symbol"] == "" and method["anchor"] == f"lines:{cited // 50}", path
		assert method["key"] != top["key"], path
	# A file that does not tokenize gets the line bucket for every finding.
	for cited in (2, broken.index("        return eval(x)", 2) + 1):
		finding = harness.identity(_finding(cited, file="app/broken.py"), head)
		assert finding["symbol"] == "" and finding["anchor"] == f"lines:{cited // 50}", cited
	docdef_top = harness.identity(_finding(2, file="app/docdef.py"), head)
	docdef_fake = harness.identity(_finding(docdef.index("        return eval(x)", 2) + 1, file="app/docdef.py"), head)
	assert docdef_top["symbol"] == "run"
	assert docdef_fake["symbol"] == "" and docdef_fake["key"] != docdef_top["key"]
	template_fake = harness.identity(_finding(3, file="app/template.py"), head)
	template_real = harness.identity(_finding(len(template), file="app/template.py"), head)
	assert template_real["symbol"] == "run"
	assert template_fake["symbol"] == "" and template_fake["anchor"] == "lines:0"
	assert template_fake["key"] != template_real["key"]
	# A well-formed class keeps its qualified name with the tokenizer check.
	good = "\n".join(head_lines + ['    DELIM = \'"""\''] + tail) + "\n"
	head = _commit(repo, {"app/good.py": good})
	assert harness.identity(_finding(good.count("\n"), file="app/good.py"), head)["symbol"] == "A.run"

def test_shared_fix_reissue_paths_keep_security_label_and_absent_rows_stay_legacy() -> None:
	text = POLLER_PATH.read_text(encoding="utf-8")
	assert text.count('security: ([.labels[]?.name] | index("ai:security") != null)') >= 3
	assert text.count("_check_triage_reissue_label_args+=(--label 'ai:security')") == 2
	deferred = _poller_function_text("security_pass_file_deferred_advisory_followups")
	assert '&& [ "${row_cited_status}" != "absent" ]; then' in deferred


def test_shared_fix_second_project_comments_instead_of_filing(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	finding_file = tmp_path / "finding.json"
	finding_file.write_text(json.dumps(_finding(3)), encoding="utf-8")
	state_one = harness.state("state_one.json", {})
	state_two = harness.state("state_two.json", {})
	result = harness.run(
		f'''
STATE_FILE="{state_one}" TRACKING_NUM=100
security_pass_file_shared_fix "$(cat {finding_file})" "orchestrator/project-100" "{head}" "pre-existing"
echo "R1 ${{SECURITY_PASS_SHARED_FIX_OUTCOME}} ${{SECURITY_PASS_SHARED_FIX_ISSUE_NUMBER}}"
SECURITY_PASS_SHARED_FIX_RUN_KEYS='[]'
STATE_FILE="{state_two}" TRACKING_NUM=200
security_pass_file_shared_fix "$(cat {finding_file})" "orchestrator/project-200" "{head}" "pre-existing"
echo "R2 ${{SECURITY_PASS_SHARED_FIX_OUTCOME}} ${{SECURITY_PASS_SHARED_FIX_ISSUE_NUMBER}}"
'''
	)
	assert "R1 filed 501" in result.stdout
	assert "R2 commented 501" in result.stdout
	key = harness.identity(_finding(3), head)["key"]
	assert _shared_fix_lines(result.stdout) == [
		f"SECURITY_PASS_SHARED_FIX key={key} outcome=filed issue=501 tracking_issue=100",
		f"SECURITY_PASS_SHARED_FIX key={key} outcome=commented issue=501 tracking_issue=200",
	]
	calls = harness.calls_text()
	assert calls.count("GH issue create") == 1
	assert calls.count("LISTING ") == 1
	assert "COMMENT 501" in calls
	body = (harness.bodies / "501.md").read_text(encoding="utf-8")
	assert body.splitlines()[0] == f"<!-- ai:security-shared-fix:v1 key={key} -->"
	assert "<!-- ai:security-finding:SEC-PRE-1 -->" in body
	assert "<!-- security-pass-advisory:100:SEC-PRE-1 -->" in body
	assert "Refs #100" in body.splitlines()
	assert "Integration branch:" not in body
	comment = (harness.bodies / "comment_501_200.md").read_text(encoding="utf-8")
	assert comment.splitlines()[0] == f"<!-- ai:security-shared-fix-report:v1 key={key} tracking=200 -->"
	assert comment.splitlines()[1].startswith("Refs #200: also reported by project #200")
	assert json.loads(state_two.read_text(encoding="utf-8"))["security_pass_shared_fix_keys"] == [{"key": key, "issue": 501}]

	# A fresh process finds another project's issue through the listing; a
	# forged marker from an untrusted author and a pull request are ignored.
	marker = f"<!-- ai:security-shared-fix:v1 key={key} -->"
	harness.listing.write_text(
		json.dumps(
			[
				{"number": 40, "state": "open", "body": marker + "\n<!-- security-pass-advisory:9:X -->", "user": {"login": "mallory"}, "author_association": "NONE"},
				{"number": 41, "state": "open", "body": marker, "user": {"login": "orch-bot"}, "author_association": "NONE", "pull_request": {}},
				{"number": 77, "state": "open", "body": marker + "\n<!-- security-pass-advisory:100:SEC-PRE-1 -->", "user": {"login": "orch-bot"}, "author_association": "NONE"},
			]
		),
		encoding="utf-8",
	)
	state_three = harness.state("state_three.json", {})
	result = harness.run(
		f'''
STATE_FILE="{state_three}" TRACKING_NUM=300
security_pass_file_shared_fix "$(cat {finding_file})" "orchestrator/project-300" "{head}" "pre-existing"
'''
	)
	assert _shared_fix_lines(result.stdout) == [f"SECURITY_PASS_SHARED_FIX key={key} outcome=commented issue=77 tracking_issue=300"]
	assert harness.calls_text().count("GH issue create") == 1
	assert "COMMENT 77" in harness.calls_text()


def test_shared_fix_closed_match_is_commented_and_stays_a_dependency(tmp_path: Path) -> None:
	"""A shared issue closed (merged or not) is never re-filed, gets the one
	report comment, and stays a fix-up dependency, so the security dependency
	hold decides (ready on ai:merged; closed without merge follows
	DEPENDENCY_WAIT_RESUME_ENABLED)."""
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	finding_file = tmp_path / "finding.json"
	finding_file.write_text(json.dumps(_finding(3)), encoding="utf-8")
	key = harness.identity(_finding(3), head)["key"]
	marker = f"<!-- ai:security-shared-fix:v1 key={key} -->"
	harness.listing.write_text(
		json.dumps([{"number": 88, "state": "closed", "body": marker + "\n<!-- security-pass-advisory:9:X -->", "user": {"login": "orch-bot"}, "author_association": "NONE"}]),
		encoding="utf-8",
	)
	blocking = tmp_path / "blocking.json"
	blocking.write_text(json.dumps({"findings": [_finding(4, finding_id="SEC-PROJ-1")]}), encoding="utf-8")
	state = harness.state("state_closed.json", {})
	result = harness.run(
		f'''
STATE_FILE="{state}" TRACKING_NUM=300
security_pass_file_shared_fix "$(cat {finding_file})" "orchestrator/project-300" "{head}" "pre-existing"
echo "RUNKEYS ${{SECURITY_PASS_SHARED_FIX_RUN_KEYS}}"
echo "DEPENDS $(security_pass_shared_fix_py dependency {blocking} "${{SECURITY_PASS_SHARED_FIX_RUN_KEYS}}")"
'''
	)
	assert _shared_fix_lines(result.stdout) == [f"SECURITY_PASS_SHARED_FIX key={key} outcome=commented issue=88 tracking_issue=300"]
	assert "GH issue create" not in harness.calls_text()
	assert "COMMENT 88" in harness.calls_text()
	closed_comment = (harness.bodies / "comment_88_300.md").read_text(encoding="utf-8")
	assert "closed with `ai:merged`" in closed_comment
	# The note states the real gate (scripts/security_dependency.py, P8c).
	assert "DEPENDENCY_WAIT_RESUME_ENABLED" in closed_comment
	assert "released only if" not in closed_comment
	run_keys = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("RUNKEYS "))[len("RUNKEYS "):])
	assert run_keys[0]["issue"] == 88 and run_keys[0]["open"] is True
	assert "DEPENDS 88" in result.stdout.splitlines()


def test_shared_fix_retry_does_not_repeat_a_posted_report_comment(tmp_path: Path) -> None:
	"""A lost comment response leaves the row pending; the retry reads the
	comments once and posts no second report comment for the same marker."""
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	key = harness.identity(_finding(3), head)["key"]
	harness.listing.write_text(
		json.dumps([{"number": 77, "state": "open", "body": f"<!-- ai:security-shared-fix:v1 key={key} -->", "user": {"login": "orch-bot"}, "author_association": "NONE"}]),
		encoding="utf-8",
	)
	comments = tmp_path / "comments.json"
	comments.write_text(
		json.dumps(
			[
				{"user": {"login": "mallory"}, "author_association": "NONE", "body": f"<!-- ai:security-shared-fix-report:v1 key={key} tracking=100 -->"},
				{"user": {"login": "orch-bot"}, "author_association": "NONE", "body": f"<!-- ai:security-shared-fix-report:v1 key={key} tracking=100 -->\nRefs #100"},
			]
		),
		encoding="utf-8",
	)
	state = harness.state(
		"state_retry.json",
		{
			"security_pass_waived_findings": [
				{"finding_id": "SEC-PRE-1", "source": "line_ownership", "followup_pending": True, "issue": None, "finding": _finding(3), "audited_head_sha": head, "justification": "pre-existing"}
			]
		},
	)
	result = harness.run(
		f'''
gh_retry() {{ "$@"; }}
gh() {{ echo "GH $*" >> "${{FAKE_CALLS}}"; if [ "$1" = "api" ]; then cat {comments}; fi; }}
STATE_FILE="{state}" TRACKING_NUM=100
security_pass_retry_shared_fix_followups "orchestrator/project-100"
'''
	)
	assert _shared_fix_lines(result.stdout) == [f"SECURITY_PASS_SHARED_FIX key={key} outcome=exists issue=77 tracking_issue=100"]
	assert "COMMENT 77" not in harness.calls_text()
	assert "issues/77/comments" in harness.calls_text()
	row = json.loads(state.read_text(encoding="utf-8"))["security_pass_waived_findings"][0]
	assert row["issue"] == 77 and "followup_pending" not in row


def _render_fixup_body_with_depends(tmp_path: Path, depends_on: str) -> str:
	heredoc_match = re.search(r"<<'PY'\n(.*?)\nPY\n", _fixup_function_text(), re.DOTALL)
	assert heredoc_match
	table_path = tmp_path / "depends_table.md"
	table_path.write_text("| ID | Severity | Location | Finding |\n|---|---|---|---|\n" + FIXUP_TABLE_ROW + "\n", encoding="utf-8")
	out_path = tmp_path / "depends_body.md"
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
	subprocess.run(
		[sys.executable, "-", str(table_path), str(out_path), "11872", "orchestrator/project-11872", "security-pass-fix-cycle-1", depends_on],
		input=heredoc_match.group(1) + "\n",
		text=True,
		check=True,
		env=env,
	)
	return out_path.read_text(encoding="utf-8")


def test_shared_fix_fixup_body_carries_depends_on_line(tmp_path: Path) -> None:
	sys.path.insert(0, str(ROOT / "scripts"))
	import security_dependency  # noqa: PLC0415

	body = _render_fixup_body_with_depends(tmp_path, "501")
	lines = body.rstrip("\n").split("\n")
	assert lines.count("- Depends on: #501") == 1
	assert "<!-- ai:security-finding:security-pass-fix-11872-security-pass-fix-cycle-1 -->" in lines
	assert lines[0] == "Refs #11872"
	assert lines[-1] == "- Managed by: AI Orchestrator"
	issue = {"number": 900, "body": body, "labels": [{"name": "ai:security"}, {"name": "ai:orchestrator-managed"}]}
	assert security_dependency.security_dependency_number(issue) == 501
	# Without the sixth argument the body is unchanged (no dependency).
	assert "Depends on" not in _render_fixup_body(tmp_path)
	assert "Depends on" not in _render_fixup_body_with_depends(tmp_path, "")
	# The fix-up creator passes the dependency and the ai:security label.
	function_text = _fixup_function_text()
	assert 'security_pass_shared_fix_py dependency "${findings_file}"' in function_text
	assert 'shared_fix_label_args=(--label "ai:security")' in function_text
	assert "SECURITY_PASS_SHARED_FIX_DEPENDS tracking_issue=" in function_text

	# Dependency rule: same normalised file and defect class, open issues only.
	repo = tmp_path / "repo"
	_commit(repo, {"README": "x\n"})
	harness = _Harness(tmp_path, repo)
	findings = tmp_path / "blocking.json"
	findings.write_text(json.dumps({"findings": [_finding(9) | {"file": "./scripts/tool.sh", "owasp_or_stride_category": "A03 Injection"}]}), encoding="utf-8")
	run_keys = json.dumps(
		[
			{"key": "a" * 64, "file": "scripts/tool.sh", "defect_class": "owasp:a03", "issue": 600, "open": True},
			{"key": "b" * 64, "file": "scripts/tool.sh", "defect_class": "owasp:a03", "issue": 501, "open": True},
			{"key": "c" * 64, "file": "scripts/tool.sh", "defect_class": "owasp:a03", "issue": 400, "open": False},
			{"key": "d" * 64, "file": "scripts/tool.sh", "defect_class": "stride:tampering", "issue": 300, "open": True},
		]
	)
	result = harness.run(f"security_pass_shared_fix_py dependency {findings} '{run_keys}'\n")
	assert result.stdout.strip() == "501"
	other = json.dumps([{"key": "d" * 64, "file": "scripts/tool.sh", "defect_class": "stride:tampering", "issue": 300, "open": True}])
	assert harness.run(f"security_pass_shared_fix_py dependency {findings} '{other}'\n").stdout.strip() == ""


def _record_advisories(harness: _Harness, head: str, env: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], Path]:
	advisory_file = harness.tmp / "advisory.json"
	advisory_file.write_text(json.dumps([_finding(3) | {"advisory": True}]), encoding="utf-8")
	state = harness.state("record_state.json", {"security_pass_cycle": 0})
	result = harness.run(
		f'''
STATE_FILE="{state}" TRACKING_NUM=100
security_pass_record_line_ownership_advisories "{advisory_file}" "{head}" "{head}" "orchestrator/project-100"
''',
		env,
	)
	return result, state


def test_shared_fix_files_immediately_while_deferral_is_on(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	result, state_path = _record_advisories(harness, head, {"SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED": "true"})
	assert "SECURITY_PASS_ADVISORY_FOLLOWUP_DEFERRED" not in result.stdout
	assert [line.split(" outcome=")[1] for line in _shared_fix_lines(result.stdout)] == ["filed issue=501 tracking_issue=100"]
	assert harness.calls_text().count("GH issue create") == 1
	row = json.loads(state_path.read_text(encoding="utf-8"))["security_pass_waived_findings"][0]
	assert row["issue"] == 501 and "followup_pending" not in row and "finding" not in row
	assert "shared default-branch fix #501 filed" in harness.tracking_comments.read_text(encoding="utf-8")


def test_shared_fix_switch_off_restores_deferral(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	result, state_path = _record_advisories(
		harness, head, {"SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED": "true", "SECURITY_PASS_SHARED_FIX_IMMEDIATE": "false"}
	)
	assert "SECURITY_PASS_ADVISORY_FOLLOWUP_DEFERRED tracking_issue=100 finding=SEC-PRE-1 source=line_ownership" in result.stdout
	assert _shared_fix_lines(result.stdout) == []
	assert harness.calls_text() == ""
	row = json.loads(state_path.read_text(encoding="utf-8"))["security_pass_waived_findings"][0]
	assert row["followup_pending"] is True and row["issue"] is None
	# The retry hook is a no-op with the switch off.
	harness.run(f'STATE_FILE="{state_path}" TRACKING_NUM=100\nsecurity_pass_retry_shared_fix_followups "orchestrator/project-100"\n', {"SECURITY_PASS_SHARED_FIX_IMMEDIATE": "false"})
	assert harness.calls_text() == ""


def test_shared_fix_listing_failure_keeps_followup_pending(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	head = _commit(repo, {"scripts/tool.sh": SHELL_TOOL})
	harness = _Harness(tmp_path, repo)
	result, state_path = _record_advisories(harness, head, {"FAKE_LISTING_FAIL": "true"})
	lines = _shared_fix_lines(result.stdout)
	assert len(lines) == 1 and lines[0].endswith(" outcome=failed issue=none tracking_issue=100")
	assert "GH issue create" not in harness.calls_text()
	row = json.loads(state_path.read_text(encoding="utf-8"))["security_pass_waived_findings"][0]
	assert row["followup_pending"] is True and row["issue"] is None and isinstance(row["finding"], dict)
	assert "not filed yet" in harness.tracking_comments.read_text(encoding="utf-8")
	# The next tick (a new process) retries the pending row and files it once.
	harness.run(f'STATE_FILE="{state_path}" TRACKING_NUM=100\nsecurity_pass_retry_shared_fix_followups "orchestrator/project-100"\n')
	assert harness.calls_text().count("GH issue create") == 1
	row = json.loads(state_path.read_text(encoding="utf-8"))["security_pass_waived_findings"][0]
	assert row["issue"] == 501 and "followup_pending" not in row
