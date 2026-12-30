"""Pre-dispatch delta count for the final CI after a merge-lease base update
(issue #10317, change 3; Refs #10097, Refs #10316).

Before this change the dispatcher (`_pr_base_sync_dispatch_final_ci`) asked
for a `[sync-quick]` run whenever the delta arm passed, and the quick run's
verify step then failed `reason=delta_selection_too_large` (178, 245 and 247
selected files against the cap of 60 on 2026-11-28), about 25 minutes before
the full suite started. Now the dispatcher runs `ci_sync_quick.sh
delta-count` first and sends a selection above the cap straight to the full
suite. Covered here:
  * scripts/ci_sync_quick.sh delta-count (output, repository-root guard,
    selector failure) and the staged-selector preference;
  * the dispatcher's replays of the three recorded over-cap cases, the
    at-cap case and every fall-back to today's behaviour;
  * the staging line in scripts/stage_workflow_support.sh.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

try:
	import yaml
except ModuleNotFoundError:  # PyYAML is absent in some test containers; the text scans below still run.
	yaml = None

_SPEC = importlib.util.spec_from_file_location("ci_sync_quick_count_helpers", Path(__file__).with_name("test_ci_sync_quick.py"))
sq = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sq)

ROOT = sq.ROOT
SCRIPT = sq.SCRIPT
LIB = sq.LIB
STAGE = ROOT / "scripts" / "stage_workflow_support.sh"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq binary not available")

# Writes STUB_SELECTED unique test paths; logs the changed files it was given.
STUB_SELECTOR = (
	"import json, os, sys\n"
	"args = sys.argv[1:]\n"
	"assert args[0] == 'select' and args[args.index('--repo-root') + 1] == '.'\n"
	"changed = open(args[args.index('--changed-files-file') + 1]).read()\n"
	"cwd_log = os.environ.get('STUB_CWD_LOG')\n"
	"if cwd_log:\n"
	"\topen(cwd_log, 'a').write(os.path.realpath(os.getcwd()) + '\\n')\n"
	"log = os.environ.get('STUB_CHANGED_LOG')\n"
	"if log:\n"
	"\topen(log, 'a').write(changed)\n"
	"n = int(os.environ.get('STUB_SELECTED', '0'))\n"
	"json.dump({'affected_tests': [{'path': f'tests/test_s{i}.py'} for i in range(n)]}, open(args[args.index('--out') + 1], 'w'))\n"
)
FAILING_SELECTOR = "import sys\nsys.exit(1)\n"
DELTA_ON = {"MERGE_BASE_SYNC_DELTA_CI_ENABLED": "true"}


def _git_repo(path: Path) -> Path:
	path.mkdir(parents=True, exist_ok=True)
	subprocess.run(["git", "init", "-q", str(path)], check=True, env=sq._clean_env())
	return path


def _lib_dir(tmp_path: Path, selector: str | None = STUB_SELECTOR, *, script_text: str | None = None) -> Path:
	"""pr_checks_lib.sh with ci_sync_quick.sh and a staged selector beside it (the review job's support bundle layout)."""
	lib_dir = tmp_path / "support-scripts"
	lib_dir.mkdir()
	shutil.copy(LIB, lib_dir / "pr_checks_lib.sh")
	shutil.copy(ROOT / "scripts" / "ci_docs_only_paths.sh", lib_dir / "ci_docs_only_paths.sh")
	(lib_dir / "ci_sync_quick.sh").write_text(script_text if script_text is not None else SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
	if selector is not None:
		(lib_dir / "prepush_affected_tests.py").write_text(selector, encoding="utf-8")
	return lib_dir


def _count(cwd: Path, script: Path, paths: str = "scripts/tool.sh\n", **env: str) -> subprocess.CompletedProcess:
	return subprocess.run(["bash", str(script), "delta-count"], cwd=cwd, input=paths, capture_output=True, text=True,
		env=sq._clean_env(**env), check=False, timeout=60)


def _dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, selected: int, overlap: str = "scripts/tool.sh",
		selector: str | None = STUB_SELECTOR, script_text: str | None = None, env: dict[str, str] | None = None):
	lib_dir = _lib_dir(tmp_path, selector, script_text=script_text)
	monkeypatch.setattr(sq, "LIB", lib_dir / "pr_checks_lib.sh")
	repo = _git_repo(tmp_path / "checkout")
	run_env = {**DELTA_ON, "STUB_SELECTED": str(selected), **(env or {})}
	result, gh_calls, _ = sq._dispatch(tmp_path, overlap=overlap, green=True, env=run_env, cwd=repo)
	return result, sq._dispatches(gh_calls)


# --- delta-count -------------------------------------------------------------


def test_delta_count_prints_the_selection_and_the_cap(tmp_path: Path) -> None:
	script = _lib_dir(tmp_path) / "ci_sync_quick.sh"
	repo = _git_repo(tmp_path / "repo")
	log = tmp_path / "changed.txt"
	result = _count(repo, script, "b.sh\na.sh\n\na.sh\n", STUB_SELECTED="3", STUB_CHANGED_LOG=str(log))
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout == "CI_SYNC_QUICK mode=delta_count outcome=ok selected=3 cap=60\n"
	assert log.read_text(encoding="utf-8").split() == ["a.sh", "b.sh"]


def test_delta_count_uses_the_cap_variable(tmp_path: Path) -> None:
	script = _lib_dir(tmp_path) / "ci_sync_quick.sh"
	repo = _git_repo(tmp_path / "repo")
	result = _count(repo, script, STUB_SELECTED="3", MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES="2")
	assert result.stdout == "CI_SYNC_QUICK mode=delta_count outcome=ok selected=3 cap=2\n"


def test_delta_count_outside_a_repository_root_fails(tmp_path: Path) -> None:
	script = _lib_dir(tmp_path) / "ci_sync_quick.sh"
	plain = tmp_path / "plain"
	plain.mkdir()
	sub = _git_repo(tmp_path / "repo") / "sub"
	sub.mkdir()
	for cwd in (plain, sub):
		result = _count(cwd, script, STUB_SELECTED="3")
		assert result.returncode == 1
		assert result.stdout == "CI_SYNC_QUICK mode=delta_count outcome=fail reason=no_repo_root\n"


def test_delta_count_selector_error_fails(tmp_path: Path) -> None:
	script = _lib_dir(tmp_path, FAILING_SELECTOR) / "ci_sync_quick.sh"
	result = _count(_git_repo(tmp_path / "repo"), script)
	assert result.returncode == 1
	assert result.stdout == "CI_SYNC_QUICK mode=delta_count outcome=fail reason=selector_failed\n"


# --- selector path -----------------------------------------------------------


def _selector_path(script: Path) -> str:
	result = subprocess.run(["bash", "-c", f"source {str(script)!r}; ci_sync_quick_selector_path"], capture_output=True, text=True,
		env=sq._clean_env(), check=True)
	return result.stdout.strip()


def test_selector_path_prefers_the_staged_copy(tmp_path: Path) -> None:
	lib_dir = _lib_dir(tmp_path)
	assert _selector_path(lib_dir / "ci_sync_quick.sh") == f"{lib_dir}/prepush_affected_tests.py"


def test_selector_path_ignores_a_symlinked_staged_copy(tmp_path: Path) -> None:
	lib_dir = _lib_dir(tmp_path, None)
	(lib_dir / "prepush_affected_tests.py").symlink_to(tmp_path / "elsewhere.py")
	assert _selector_path(lib_dir / "ci_sync_quick.sh") == f"{lib_dir}/../workflow-templates/.claude/hooks/prepush_affected_tests.py"


def test_the_repository_layout_still_uses_the_hooks_selector() -> None:
	assert not (ROOT / "scripts" / "prepush_affected_tests.py").exists()
	path = Path(_selector_path(SCRIPT)).resolve()
	assert path == ROOT / "workflow-templates" / ".claude" / "hooks" / "prepush_affected_tests.py"


def test_stage_workflow_support_stages_the_selector_optionally() -> None:
	text = STAGE.read_text(encoding="utf-8")
	assert 'selector_name="prepush_affected_tests.py"' in text
	assert 'selector_src=".codex-workflow-src/workflow-templates/.claude/hooks/${selector_name}"' in text
	assert 'if [ -f "${selector_src}" ] && [ ! -L "${selector_src}" ]; then' in text
	assert 'install -m 0644 "${selector_src}" "${SUPPORT_SCRIPTS_DIR}/${selector_name}"' in text


# --- dispatcher --------------------------------------------------------------


@pytest.mark.parametrize("selected", [178, 245, 247])
def test_over_cap_replays_dispatch_the_full_suite_directly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selected: int) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=selected)
	assert len(runs) == 1, result.stdout + result.stderr
	assert not any("sync_quick" in arg for arg in runs[0])
	assert f"CI_SYNC_QUICK mode=delta_count outcome=ok selected={selected} cap=60" in result.stdout
	assert "reason=delta_selection_too_large sync_quick=false" in result.stdout


def test_a_selection_at_the_cap_gets_the_quick_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=60)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=ok selected=60 cap=60" in result.stdout
	assert "reason=delta_overlap sync_quick=true" in result.stdout


def test_the_count_follows_the_cap_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=5, env={"MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES": "4"})
	assert len(runs) == 1 and not any("sync_quick" in arg for arg in runs[0]), result.stdout + result.stderr
	assert "reason=delta_selection_too_large sync_quick=false" in result.stdout


def test_a_count_failure_keeps_the_quick_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=500, selector=FAILING_SELECTOR)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=fail reason=selector_failed" in result.stdout
	assert "reason=delta_overlap sync_quick=true" in result.stdout


def test_an_older_script_without_delta_count_keeps_the_quick_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	old_script = SCRIPT.read_text(encoding="utf-8").replace("\t\tdelta-count) ci_sync_quick_delta_count ;;\n", "")
	assert "delta-count) ci_sync_quick_delta_count" not in old_script
	result, runs = _dispatch(tmp_path, monkeypatch, selected=500, script_text=old_script)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=fail reason=no_output" in result.stdout
	assert "reason=delta_overlap sync_quick=true" in result.stdout


def test_no_repository_root_keeps_the_quick_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	lib_dir = _lib_dir(tmp_path)
	monkeypatch.setattr(sq, "LIB", lib_dir / "pr_checks_lib.sh")
	result, gh_calls, _ = sq._dispatch(tmp_path, overlap="scripts/tool.sh", green=True, env={**DELTA_ON, "STUB_SELECTED": "500"})
	runs = sq._dispatches(gh_calls)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "reason=no_repo_root" in result.stdout


def test_the_delta_switch_off_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=500, env={"MERGE_BASE_SYNC_DELTA_CI_ENABLED": "false"})
	assert len(runs) == 1 and not any("sync_quick" in arg for arg in runs[0])
	assert "mode=delta_count" not in result.stdout
	assert "reason=overlap_other sync_quick=false" in result.stdout


def test_a_ci_wiring_only_overlap_is_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	result, runs = _dispatch(tmp_path, monkeypatch, selected=500, overlap=".github/workflows/ci.yml")
	assert len(runs) == 1 and "sync_quick=true" in runs[0]
	assert "mode=delta_count" not in result.stdout
	assert "reason=ci_wiring_only sync_quick=true" in result.stdout


def test_the_count_gets_the_overlap_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	log = tmp_path / "changed.txt"
	result, runs = _dispatch(tmp_path, monkeypatch, selected=1, overlap="scripts/tool.sh,README.md", env={"STUB_CHANGED_LOG": str(log)})
	assert len(runs) == 1, result.stdout + result.stderr
	assert log.read_text(encoding="utf-8").split() == ["README.md", "scripts/tool.sh"]


def test_the_dispatcher_makes_no_extra_api_call_for_the_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	lib_dir = _lib_dir(tmp_path)
	monkeypatch.setattr(sq, "LIB", lib_dir / "pr_checks_lib.sh")
	repo = _git_repo(tmp_path / "checkout")
	_, counted_calls, counted_api = sq._dispatch(tmp_path, overlap="scripts/tool.sh", green=True, env={**DELTA_ON, "STUB_SELECTED": "1"}, cwd=repo)
	other = tmp_path / "other"
	other.mkdir()
	_, plain_calls, plain_api = sq._dispatch(other, overlap="scripts/tool.sh", green=True, env={**DELTA_ON, "STUB_SELECTED": "1"})
	assert counted_api == plain_api
	assert [c for c in counted_calls if c[:1] == ["api"]] == [c for c in plain_calls if c[:1] == ["api"]]
	assert json.dumps(sq._dispatches(counted_calls)) == json.dumps(sq._dispatches(plain_calls))


# --- issue #10401: cap forwarding, selector staging, count directory ---------

CAP_ENV_VALUE = "${{ vars.MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES || '60' }}"
WORKFLOWS = (ROOT / ".github" / "workflows" / "review_autofix.yml", ROOT / ".github" / "workflows" / "orchestrate_poll.yml")


def _env_blocks(doc: dict):
	for job in (doc.get("jobs") or {}).values():
		if not isinstance(job, dict):
			continue
		yield job.get("env") or {}
		for step in job.get("steps") or []:
			if isinstance(step, dict):
				yield step.get("env") or {}


def _mapping_siblings(lines: list[str], index: int) -> list[str]:
	"""Lines of the YAML mapping that holds lines[index], at its indentation (text scan, no PyYAML)."""
	indent = len(lines[index]) - len(lines[index].lstrip(" "))
	siblings = []
	for direction in (-1, 1):
		i = index + direction
		while 0 <= i < len(lines):
			line = lines[i]
			stripped = line.lstrip(" ")
			if not stripped or stripped.startswith("#"):
				i += direction
				continue
			depth = len(line) - len(stripped)
			if depth < indent:
				break
			if depth == indent:
				siblings.append(stripped)
			i += direction
	return siblings


def test_review_and_poller_lease_steps_forward_the_delta_cap() -> None:
	sites = 0
	cap_line = f"MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES: {CAP_ENV_VALUE}"
	for path in WORKFLOWS:
		lines = path.read_text(encoding="utf-8").splitlines()
		for index, line in enumerate(lines):
			if line.lstrip(" ").startswith("MERGE_LEASE_READY_GRANT_ENABLED:"):
				sites += 1
				assert cap_line in _mapping_siblings(lines, index), f"{path.name}:{index + 1}"
		if yaml is not None:
			for env in _env_blocks(yaml.safe_load("\n".join(lines))):
				if isinstance(env, dict) and "MERGE_LEASE_READY_GRANT_ENABLED" in env:
					assert env.get("MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES") == CAP_ENV_VALUE, path.name
	assert sites >= 7


def test_deterministic_skip_merge_sparse_checkout_has_the_selector() -> None:
	text = WORKFLOWS[0].read_text(encoding="utf-8")
	job = text[text.index("\n  deterministic-skip-merge:\n"):]
	step = job[job.index("- name: Checkout merge-base freshness helper\n"):]
	step = step[:step.index("sparse-checkout-cone-mode: false")]
	sparse = step[step.index("sparse-checkout: |\n"):].split()
	assert "workflow-templates/.claude/hooks/prepush_affected_tests.py" in sparse
	assert "scripts/ci_sync_quick.sh" in sparse
	if yaml is not None:
		doc = yaml.safe_load(text)
		steps = doc["jobs"]["deterministic-skip-merge"]["steps"]
		parsed = next(s for s in steps if s.get("name") == "Checkout merge-base freshness helper")
		assert "workflow-templates/.claude/hooks/prepush_affected_tests.py" in parsed["with"]["sparse-checkout"].split()
		assert parsed["with"]["sparse-checkout-cone-mode"] is False


def _relative_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: Path | None, candidate: Path, selected: int, cwd_log: Path):
	# The deterministic-skip-merge step sources the library by a relative path.
	_lib_dir(tmp_path)
	monkeypatch.setattr(sq, "LIB", Path("support-scripts") / "pr_checks_lib.sh")
	env = {**DELTA_ON, "STUB_SELECTED": str(selected), "STUB_CWD_LOG": str(cwd_log), "DET_SKIP_SECURITY_PASS_CHECKOUT": str(candidate)}
	if cwd is not None:
		shutil.copytree(tmp_path / "support-scripts", cwd / "support-scripts")
	result, gh_calls, _ = sq._dispatch(tmp_path, overlap="scripts/tool.sh", green=True, env=env, cwd=cwd)
	return result, sq._dispatches(gh_calls)


def test_count_runs_in_the_pr_checkout_when_cwd_is_not_a_repository_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	pr_head = _git_repo(tmp_path / "pr-head")
	cwd_log = tmp_path / "cwd.txt"
	result, runs = _relative_dispatch(tmp_path, monkeypatch, None, pr_head, 500, cwd_log)
	assert len(runs) == 1 and not any("sync_quick" in arg for arg in runs[0]), result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=ok selected=500 cap=60" in result.stdout
	assert "reason=delta_selection_too_large sync_quick=false" in result.stdout
	assert "no_repo_root" not in result.stdout
	assert cwd_log.read_text(encoding="utf-8").split() == [str(pr_head.resolve())]


def test_count_keeps_the_cwd_when_it_is_a_repository_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	checkout = _git_repo(tmp_path / "checkout")
	other = _git_repo(tmp_path / "pr-head")
	cwd_log = tmp_path / "cwd.txt"
	result, runs = _relative_dispatch(tmp_path, monkeypatch, checkout, other, 1, cwd_log)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=ok selected=1 cap=60" in result.stdout
	assert cwd_log.read_text(encoding="utf-8").split() == [str(checkout.resolve())]


def test_a_pr_checkout_that_is_not_a_work_tree_root_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	sub = _git_repo(tmp_path / "pr-head") / "sub"
	sub.mkdir()
	cwd_log = tmp_path / "cwd.txt"
	result, runs = _relative_dispatch(tmp_path, monkeypatch, None, sub, 500, cwd_log)
	assert len(runs) == 1 and "sync_quick=true" in runs[0], result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=fail reason=no_repo_root" in result.stdout
	assert "reason=delta_overlap sync_quick=true" in result.stdout
	assert not cwd_log.exists()


def test_count_runs_in_the_count_checkout_when_the_security_pass_checkout_is_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Security pass off: no .codex-skip-pr-head, only the credential-free
	# .codex-skip-count-head that review_autofix.yml checks out for the count.
	workspace = tmp_path / "workspace"
	count_head = _git_repo(workspace / ".codex-skip-count-head")
	cwd_log = tmp_path / "cwd.txt"
	_lib_dir(tmp_path)
	monkeypatch.setattr(sq, "LIB", Path("support-scripts") / "pr_checks_lib.sh")
	env = {**DELTA_ON, "STUB_SELECTED": "500", "STUB_CWD_LOG": str(cwd_log), "GITHUB_WORKSPACE": str(workspace)}
	result, gh_calls, _ = sq._dispatch(tmp_path, overlap="scripts/tool.sh", green=True, env=env)
	runs = sq._dispatches(gh_calls)
	assert len(runs) == 1 and not any("sync_quick" in arg for arg in runs[0]), result.stdout + result.stderr
	assert "CI_SYNC_QUICK mode=delta_count outcome=ok selected=500 cap=60" in result.stdout
	assert "reason=delta_selection_too_large sync_quick=false" in result.stdout
	assert "no_repo_root" not in result.stdout
	assert cwd_log.read_text(encoding="utf-8").split() == [str(count_head.resolve())]


def test_deterministic_skip_merge_has_a_credential_free_count_checkout() -> None:
	text = WORKFLOWS[0].read_text(encoding="utf-8")
	job = text[text.index("\n  deterministic-skip-merge:\n"):]
	step = job[job.index("- name: Checkout PR head for delta count\n"):]
	step = step[:step.index("\n      - name: ")]
	assert "if: ${{ needs.gate.outputs.det_skip_security_pass != 'true' && env.REVIEW_FINAL_CI_WORKFLOW != '' }}" in step
	assert "persist-credentials: false" in step
	assert "token: ${{ github.token }}" in step
	assert "secrets." not in step
	assert "ref: ${{ needs.gate.outputs.head_sha }}" in step
	assert "path: .codex-skip-count-head" in step
	if yaml is not None:
		steps = yaml.safe_load(text)["jobs"]["deterministic-skip-merge"]["steps"]
		names = [s.get("name") for s in steps]
		parsed = steps[names.index("Checkout PR head for delta count")]
		assert parsed["with"]["persist-credentials"] is False
		assert parsed["continue-on-error"] is True
		assert names.index("Checkout merge-base freshness helper") < names.index("Checkout PR head for delta count")
