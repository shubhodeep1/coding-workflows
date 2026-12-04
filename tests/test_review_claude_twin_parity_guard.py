"""Review commit step withholds template edits a live `.claude/` twin cannot follow (issue #10386).

PR #10252: the implement commit left `.claude/hooks/prepush_affected_tests.py`
and its `workflow-templates/.claude/` template identical. The review editor
(which may write the template but never the live twin) changed the template in
its first round, the pair stopped matching, the parity test went red in the
final CI, and no later review round could repair it.

`scripts/review_commit_changes.sh` now runs `sync_claude_live_copies.py
review-guard` before staging. A template whose pair was identical at the
reviewed head, whose live twin the PR changed, and which the edit leaves
different is restored to the reviewed head; the editor's other edits are
committed. These tests run the real commit step in a scratch repository with
the helper staged beside it, as the workflow's support bundle does.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMIT_SCRIPT = REPO_ROOT / "scripts" / "review_commit_changes.sh"
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync_claude_live_copies.py"
WRITE_GUARD = REPO_ROOT / "scripts" / "write_guard.sh"
CHANGES_LOST_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_editor_uncommitted_changes.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
STAGE_SCRIPT = REPO_ROOT / "scripts" / "stage_workflow_support.sh"
HOOK = "hooks/prepush_affected_tests.py"
TEMPLATE = f"workflow-templates/.claude/{HOOK}"
LIVE = f".claude/{HOOK}"
WITHHELD_LINE = "- none (edits withheld for safety: claude_twin_parity)"


def _env(home: Path) -> dict[str, str]:
	return {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(home),
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": os.devnull,
		"PYTHONDONTWRITEBYTECODE": "1",
	}


def _git(root: Path, *args: str) -> str:
	return subprocess.run(
		["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
		cwd=root, capture_output=True, text=True, check=True, env=_env(root.parent),
	).stdout.strip()


def _write(root: Path, path: str, text: str) -> None:
	(root / path).parent.mkdir(parents=True, exist_ok=True)
	(root / path).write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, *, live_twin: bool = True, pr_changes_live: bool = True, drift_at_head: bool = False) -> tuple[Path, str]:
	"""Scratch repo: base commit, then a PR commit shaped like PR #10252's implement commit."""
	root = tmp_path / "repo"
	root.mkdir()
	_git(root, "init", "-q", "-b", "main")
	_write(root, TEMPLATE, "v1\n")
	if live_twin:
		_write(root, LIVE, "v1\n")
	_write(root, "README.md", "readme\n")
	_write(root, ".github/ai/claude_template_divergence.json", '{"divergent": {}}\n')
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	base = _git(root, "rev-parse", "HEAD")
	_git(root, "checkout", "-q", "-b", "ai/issue-10249")
	if pr_changes_live and live_twin:
		_write(root, TEMPLATE, "v2\n")
		_write(root, LIVE, "v2-live\n" if drift_at_head else "v2\n")
	else:
		_write(root, "scripts/other.sh", "echo other\n")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "AI implementation for issue #10249")
	_git(root, "remote", "add", "origin", "https://example.invalid/owner/repo.git")
	return root, base


def _run_commit(tmp_path: Path, root: Path, base: str, *, helper: bool = True, extra_env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str]:
	support = tmp_path / "support"
	support.mkdir(exist_ok=True)
	shutil.copy2(COMMIT_SCRIPT, support / COMMIT_SCRIPT.name)
	shutil.copy2(WRITE_GUARD, support / WRITE_GUARD.name)
	if helper:
		shutil.copy2(SYNC_SCRIPT, support / SYNC_SCRIPT.name)
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	github_env = tmp_path / "github_env"
	github_output = tmp_path / "github_output"
	committed = runtime / "committed_files.txt"
	summary = tmp_path / "editor_summary.txt"
	summary.write_text("Changes made:\n- updated the template\n\nChange status:\n- edited\n", encoding="utf-8")
	last_diff = tmp_path / "last_run.diff"
	last_diff.write_text("", encoding="utf-8")
	env = {
		**_env(tmp_path),
		"CAN_PUSH": "true",
		"IS_WORKFLOW_SOURCE_REPO": "true",
		"ALLOW_WORKFLOW_EDITS": "true",
		"RUNTIME_DIR": str(runtime),
		"COMMITTED_FILES_FILE": str(committed),
		"GITHUB_ENV": str(github_env),
		"GITHUB_OUTPUT": str(github_output),
		"LAST_RUN_DIFF_FILE": str(last_diff),
		"EDITOR_SUMMARY_FILE": str(summary),
		"GH_PAT": "dummy",
		"GITHUB_REPOSITORY": "owner/repo",
		"PR_NUMBER": "10252",
		"REVIEW_TWIN_PARITY_BASE_SHA": base,
		"TMPDIR": str(tmp_path),
	}
	if extra_env:
		env.update(extra_env)
	result = subprocess.run(["bash", str(support / COMMIT_SCRIPT.name)], check=False, cwd=root, capture_output=True, text=True, env=env, timeout=120)
	values: dict[str, str] = {}
	if github_env.exists():
		for line in github_env.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			values[key] = value
	return result, values, committed.read_text(encoding="utf-8") if committed.exists() else ""


def _commit_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("REVIEW_CLAUDE_TWIN_PARITY phase=commit ") and "withheld_path" not in line]


def _head_file(root: Path, path: str) -> str:
	return _git(root, "show", f"HEAD:{path}")


def test_template_edit_is_withheld_and_other_edits_are_committed(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	_write(root, "README.md", "readme updated\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 reason=none"]
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, TEMPLATE) == "v2"
	assert _head_file(root, "README.md") == "readme updated"
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert committed.strip() == "- README.md"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert env["REVIEW_CLAUDE_TWIN_COMMITTED_HEAD"] == _git(root, "rev-parse", "HEAD")
	assert env["DID_COMMIT"] == "true"
	assert (tmp_path / "runtime" / "review_claude_twin_withheld.txt").read_text(encoding="utf-8") == TEMPLATE + "\n"


def test_pr_10252_first_round_template_only_edit_commits_nothing(tmp_path: Path) -> None:
	"""Replay of PR #10252's first autofix round: the template edit is not pushed."""
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v2\n# 67 insertions the live twin cannot follow\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert "REVIEW_CLAUDE_TWIN_COMMITTED_HEAD" not in env
	assert (root / TEMPLATE).read_text(encoding="utf-8") == (root / LIVE).read_text(encoding="utf-8")


def test_deleted_template_is_restored(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	(root / TEMPLATE).unlink()
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"


@pytest.mark.parametrize(
	"shape",
	[
		pytest.param({"pr_changes_live": False}, id="pending_sync_8405"),
		pytest.param({"live_twin": False}, id="no_live_twin"),
		pytest.param({"drift_at_head": True}, id="already_drifted_at_head"),
	],
)
def test_edit_is_committed_as_today_outside_the_guarded_case(tmp_path: Path, shape: dict) -> None:
	root, base = _repo(tmp_path, **shape)
	_write(root, TEMPLATE, "v3 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, TEMPLATE) == "v3 editor"
	assert committed.strip() == f"- {TEMPLATE}"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=clean withheld=0 reason=none"]


@pytest.mark.parametrize(
	("helper", "extra_env", "reason"),
	[
		pytest.param(True, {"REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED": "false"}, "switch_off", id="switch_off"),
		pytest.param(False, {}, "helper_absent", id="helper_absent"),
		pytest.param(True, {"REVIEW_TWIN_PARITY_BASE_SHA": "", "GITHUB_BASE_REF": ""}, "base_unavailable", id="base_unavailable"),
		pytest.param(True, {"REVIEW_TWIN_PARITY_BASE_SHA": "0" * 40}, "helper_error", id="helper_error"),
	],
)
def test_guard_fails_open_to_todays_push(tmp_path: Path, helper: bool, extra_env: dict[str, str], reason: str) -> None:
	root, base = _repo(tmp_path)
	_write(root, TEMPLATE, "v3 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, helper=helper, extra_env=extra_env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, TEMPLATE) == "v3 editor"
	assert committed.strip() == f"- {TEMPLATE}"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	outcome = "error" if reason == "helper_error" else "skipped"
	assert _commit_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome={outcome} withheld=0 reason={reason}"]


def test_changes_lost_detector_is_suppressed_for_withheld_edits(tmp_path: Path) -> None:
	summary = tmp_path / "summary.txt"
	summary.write_text("Changes made:\n- updated workflow-templates/.claude/hooks/x.py\n\nChange status:\n- edited\n", encoding="utf-8")
	github_env = tmp_path / "github_env"

	def run(extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
		github_env.write_text("", encoding="utf-8")
		env = {**_env(tmp_path), "EDITOR_SUMMARY_FILE": str(summary), "GITHUB_ENV": str(github_env), "SUPPORT_SCRIPTS_DIR": str(tmp_path / "none"), "CAN_PUSH": "true", **extra}
		return subprocess.run(["bash", str(CHANGES_LOST_SCRIPT)], check=False, capture_output=True, text=True, env=env, timeout=60)

	suppressed = run({"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "1", "DID_COMMIT": "false"})
	assert suppressed.returncode == 0, suppressed.stderr
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=changes_lost outcome=suppressed withheld=1" in suppressed.stdout
	assert github_env.read_text(encoding="utf-8").strip() == "EDITOR_CHANGES_LOST=false"
	# The detector also runs after a ledger-only commit (DID_COMMIT=true with
	# LEDGER_ONLY_COMMIT_STRICT=true); the withheld edit is not lost there either.
	ledger_only = run({"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "1", "DID_COMMIT": "true", "LEDGER_ONLY_COMMIT_STRICT": "true"})
	assert ledger_only.returncode == 0, ledger_only.stderr
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=changes_lost outcome=suppressed withheld=1" in ledger_only.stdout
	assert github_env.read_text(encoding="utf-8").strip() == "EDITOR_CHANGES_LOST=false"
	# Without withheld edits the detector still reports the lost claim as today.
	baseline = run({"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "0", "DID_COMMIT": "false"})
	assert baseline.returncode == 0, baseline.stderr
	assert github_env.read_text(encoding="utf-8").strip() == "EDITOR_CHANGES_LOST=true"


def test_commit_step_wires_the_base_sha_and_default_on_switch() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.index("      - name: Commit changes\n")
	step = text[start:text.index("\n      - name: ", start + 1)]
	env_block = step[step.index("        env:\n"):step.index("        run: |")]
	assert "          REVIEW_TWIN_PARITY_BASE_SHA: ${{ needs.gate.outputs.base_sha }}\n" in env_block
	assert "          REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED: ${{ vars.REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED || 'true' }}\n" in env_block
	assert 'bash "${SUPPORT_SCRIPTS_DIR}/review_commit_changes.sh"' in step


def test_support_bundle_stages_the_helper_as_optional() -> None:
	text = STAGE_SCRIPT.read_text(encoding="utf-8")
	assert 'OPTIONAL_BOOTSTRAP_SCRIPTS="${OPTIONAL_BOOTSTRAP_SCRIPTS} sync_claude_live_copies.py"' in text


def test_dotted_file_name_is_withheld_not_skipped(tmp_path: Path) -> None:
	"""`..` inside a name (not a path component) is valid in both the helper and the shell loop."""
	root, base = _repo(tmp_path)
	dotted = "hooks/a..b.py"
	_write(root, f"workflow-templates/.claude/{dotted}", "d1\n")
	_write(root, f".claude/{dotted}", "d1\n")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "PR adds a dotted twin pair")
	_write(root, f"workflow-templates/.claude/{dotted}", "d2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / f"workflow-templates/.claude/{dotted}").read_text(encoding="utf-8") == "d1\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert "outcome=invalid_path" not in result.stdout


def test_backslash_file_name_is_withheld_not_skipped(tmp_path: Path) -> None:
	"""A backslash is printable ASCII the helper lists; the shell must restore it too."""
	root, base = _repo(tmp_path)
	odd = "hooks/a\\b.py"
	_write(root, f"workflow-templates/.claude/{odd}", "d1\n")
	_write(root, f".claude/{odd}", "d1\n")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "PR adds a twin pair with a backslash in its name")
	_write(root, f"workflow-templates/.claude/{odd}", "d2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / f"workflow-templates/.claude/{odd}").read_text(encoding="utf-8") == "d1\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert "outcome=invalid_path" not in result.stdout


def test_glob_character_file_name_is_withheld(tmp_path: Path) -> None:
	"""The helper passes literal pathspecs, so `[1]` names its own file, not a sibling `a1.py`."""
	root, base = _repo(tmp_path)
	odd = "hooks/a[1].py"
	_write(root, f"workflow-templates/.claude/{odd}", "d1\n")
	_write(root, f".claude/{odd}", "d1\n")
	_write(root, "workflow-templates/.claude/hooks/a1.py", "s1\n")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "PR adds a twin pair with glob characters in its name")
	_write(root, f"workflow-templates/.claude/{odd}", "d2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / f"workflow-templates/.claude/{odd}").read_text(encoding="utf-8") == "d1\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert "outcome=invalid_path" not in result.stdout


def test_restore_failure_fails_closed(tmp_path: Path) -> None:
	"""A path the helper withholds is never committed when it cannot be restored."""
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	# An exported bash function (no executable wrapper, so a noexec TMPDIR
	# still works) makes only `git restore` fail inside the commit step.
	failing_restore = '() { if [ "$1" = "restore" ]; then return 1; fi; command git "$@"; }'
	result, env, _ = _run_commit(tmp_path, root, base, extra_env={"BASH_FUNC_git%%": failing_restore})
	assert result.returncode != 0
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=restore_failed path={TEMPLATE}" in result.stdout
	assert _commit_lines(result.stdout)[-1] == "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=error withheld=0 reason=restore_failed"
	assert _git(root, "rev-parse", "HEAD") == reviewed


def test_withheld_edit_holds_auto_merge_and_ready_label() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	for name in ("Single-issue security pass", "Enable auto-merge on PR", "Mark linked issues ready to merge", "Telegram success"):
		start = text.index(f"      - name: {name}\n")
		step = text[start:text.index("\n      - name: ", start + 1)]
		if_line = next(line for line in step.splitlines() if line.startswith("        if: "))
		assert "(env.REVIEW_CLAUDE_TWIN_WITHHELD_COUNT || '0') == '0'" in if_line, name
