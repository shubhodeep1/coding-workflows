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
		# Issue #11344: the withhold tests run with the mirror off; the mirror
		# tests below turn it on explicitly (MIRROR_ENV).
		"REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "false",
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
	return [line for line in output.splitlines() if line.startswith("REVIEW_CLAUDE_TWIN_PARITY phase=commit ") and "withheld_path" not in line and "mirrored_path" not in line]


def _head_file(root: Path, path: str) -> str:
	return _git(root, "show", f"HEAD:{path}")


def test_template_edit_is_withheld_and_other_edits_are_committed(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	_write(root, "README.md", "readme updated\n")
	result, env, committed = _run_commit(tmp_path, root, base)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=0 reason=none"]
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
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=clean withheld=0 mirrored=0 reason=none"]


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
	assert _commit_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome={outcome} withheld=0 mirrored=0 reason={reason}"]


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
	assert _commit_lines(result.stdout)[-1] == "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=error withheld=0 mirrored=0 reason=restore_failed"
	assert _git(root, "rev-parse", "HEAD") == reviewed


def test_withheld_edit_holds_auto_merge_and_ready_label() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	for name in ("Single-issue security pass", "Enable auto-merge on PR", "Mark linked issues ready to merge", "Telegram success"):
		start = text.index(f"      - name: {name}\n")
		step = text[start:text.index("\n      - name: ", start + 1)]
		if_line = next(line for line in step.splitlines() if line.startswith("        if: "))
		assert "(env.REVIEW_CLAUDE_TWIN_WITHHELD_COUNT || '0') == '0'" in if_line, name


# --- issue #11344: mirror the template edit to the live twin -----------------

MIRROR_ENV = {
	"REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "true",
	"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "owner/repo",
	"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": "true",
	"MERGE_LEASE_ENABLED": "true",
	# Issue #12798: the #11344/#11999/#12205 tests pin today's behaviour with
	# the follow-after-merge switch off; FOLLOW_ENV below turns it on.
	"CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED": "false",
}
TRAILER = f"AI-Claude-Live-Mirror: {LIVE}"


def _ls_mode(root: Path, path: str) -> str:
	return _git(root, "ls-tree", "HEAD", "--", path).split()[0]


def test_mirrored_template_edit_is_copied_to_the_live_twin_and_committed_with_trailer(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	(root / TEMPLATE).chmod(0o755)
	_write(root, "README.md", "readme updated\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=mirrored_path path={LIVE}" in result.stdout
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=mirrored withheld=0 mirrored=1 reason=none"]
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, TEMPLATE) == "v3 editor"
	assert _head_file(root, LIVE) == "v3 editor"
	assert _ls_mode(root, TEMPLATE) == _ls_mode(root, LIVE) == "100755"
	assert (root / LIVE).read_bytes() == (root / TEMPLATE).read_bytes()
	message = _git(root, "log", "-1", "--format=%B")
	assert message.splitlines()[0] == "[ai-autofix] apply PR fixes"
	assert TRAILER in message.splitlines()
	assert sorted(committed.strip().splitlines()) == sorted([f"- {LIVE}", "- README.md", f"- {TEMPLATE}"])
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "1"
	assert env["REVIEW_CLAUDE_TWIN_COMMITTED_HEAD"] == _git(root, "rev-parse", "HEAD")
	assert (tmp_path / "runtime" / "review_claude_twin_mirrored.txt").read_text(encoding="utf-8") == LIVE + "\n"
	# No stray temporary copy is left next to the live file.
	assert not list((root / ".claude" / "hooks").glob(".review-twin-mirror.*"))


def test_mirror_switch_off_keeps_withhold(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "false"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=0 reason=none"]


@pytest.mark.parametrize(
	"override",
	[
		pytest.param({"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": "false"}, id="hold_off"),
		pytest.param({"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "someone/else"}, id="foreign_repository"),
		pytest.param({"MERGE_LEASE_ENABLED": "off"}, id="lease_off"),
	],
)
def test_mirror_withholds_where_the_human_hold_does_not_cover_the_repository(tmp_path: Path, override: dict[str, str]) -> None:
	root, base = _repo(tmp_path)
	_write(root, TEMPLATE, "v3 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, **override})
	assert result.returncode == 0, result.stdout + result.stderr
	assert committed.strip() == WITHHELD_LINE
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=0 reason=mirror_hold_unavailable"]


def test_deleted_template_or_unsupported_name_is_still_withheld(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	(root / TEMPLATE).unlink()
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert committed.strip() == WITHHELD_LINE
	assert _commit_lines(result.stdout)[-1].endswith("withheld=1 mirrored=0 reason=mirror_path_unsupported")


def test_dotted_name_is_withheld_not_mirrored(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	dotted = "hooks/a..b.py"
	_write(root, f"workflow-templates/.claude/{dotted}", "d1\n")
	_write(root, f".claude/{dotted}", "d1\n")
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "PR adds a dotted twin pair")
	_write(root, f"workflow-templates/.claude/{dotted}", "d2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / f".claude/{dotted}").read_text(encoding="utf-8") == "d1\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"


def test_copy_failure_falls_back_to_withhold(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	_write(root, TEMPLATE, "v3 editor\n")
	# The verify step fails (exported bash function), so the copy is undone.
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "BASH_FUNC_cmp%%": "() { return 1; }"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=0 reason=mirror_failed"]
	assert not list((root / ".claude" / "hooks").glob(".review-twin-mirror.*"))


def _write_guard(tmp_path: Path, phase: str, paths: list[str], allow: str | None) -> subprocess.CompletedProcess[str]:
	listing = tmp_path / "staged.txt"
	listing.write_text("".join(f"{path}\n" for path in paths), encoding="utf-8")
	env = {**_env(tmp_path), "TMPDIR": str(tmp_path)}
	if allow is not None:
		env["WRITE_GUARD_REVIEW_CLAUDE_LIVE_ALLOW_FILE"] = allow
	return subprocess.run(["bash", str(WRITE_GUARD), phase, str(listing)], check=False, cwd=tmp_path, capture_output=True, text=True, env=env, timeout=60)


def test_write_guard_admits_only_mirrored_live_paths(tmp_path: Path) -> None:
	allow = tmp_path / "mirrored.txt"
	allow.write_text(LIVE + "\n", encoding="utf-8")
	admitted = _write_guard(tmp_path, "review_editor", [LIVE, TEMPLATE, "README.md"], str(allow))
	assert admitted.returncode == 0, admitted.stdout + admitted.stderr
	blocked = _write_guard(tmp_path, "review_editor", [LIVE, ".claude/settings.json"], str(allow))
	assert blocked.returncode == 1
	assert "WRITE_GUARD_BLOCK: phase=review_editor path=.claude/settings.json reason=claude_live_not_mirrored" in blocked.stdout
	assert f"path={LIVE} " not in blocked.stdout
	# An empty list admits no live path; a missing list blocks every live path.
	(tmp_path / "empty.txt").write_text("", encoding="utf-8")
	assert _write_guard(tmp_path, "review_editor", [LIVE], str(tmp_path / "empty.txt")).returncode == 1
	assert _write_guard(tmp_path, "review_editor", [LIVE], str(tmp_path / "missing.txt")).returncode == 1
	# Unset (or another phase): today's behaviour.
	assert _write_guard(tmp_path, "review_editor", [".claude/settings.json"], None).returncode == 0
	assert _write_guard(tmp_path, "implement", [".claude/settings.json"], str(tmp_path / "missing.txt")).returncode == 0


def test_commit_step_withholds_a_live_edit_that_was_not_mirrored(tmp_path: Path) -> None:
	"""Issue #11999: an unmirrored live edit is restored, not a whole-step failure."""
	root, base = _repo(tmp_path)
	_write(root, ".claude/other.txt", "o1\n")
	reviewed = _commit_pr(root, "PR adds another live file")
	_write(root, TEMPLATE, "v3 editor\n")
	_write(root, ".claude/other.txt", "o2 not mirrored\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "claude_live_not_mirrored" not in result.stdout
	assert (root / ".claude/other.txt").read_text(encoding="utf-8") == "o1\n"
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, ".claude/other.txt") == "o1"
	assert _head_file(root, LIVE) == "v3 editor"
	assert sorted(committed.strip().splitlines()) == sorted([f"- {LIVE}", f"- {TEMPLATE}"])
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path=.claude/other.txt" in result.stdout
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=1 reason=live_edit_not_mirrored"]


def test_mirror_withholds_a_twin_pair_edited_together_and_commits_other_edits(tmp_path: Path) -> None:
	"""Replay of run 51743366668: a doc pair edited together no longer drops the whole commit."""
	root, base = _repo(tmp_path)
	doc_live = ".claude/docs/x.md"
	doc_template = f"workflow-templates/{doc_live}"
	_write(root, doc_live, "doc1\n")
	_write(root, doc_template, "doc1\n")
	reviewed = _commit_pr(root, "PR adds a doc twin pair")
	_write(root, TEMPLATE, "v3 editor\n")
	_write(root, doc_live, "doc2 editor\n")
	_write(root, doc_template, "doc2 editor\n")
	_write(root, "README.md", "readme updated\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, LIVE) == "v3 editor"
	assert _head_file(root, TEMPLATE) == "v3 editor"
	assert TRAILER in _git(root, "log", "-1", "--format=%B").splitlines()
	for path in (doc_live, doc_template):
		assert (root / path).read_text(encoding="utf-8") == "doc1\n"
		assert _head_file(root, path) == "doc1"
	assert _head_file(root, "README.md") == "readme updated"
	assert sorted(committed.strip().splitlines()) == sorted([f"- {LIVE}", "- README.md", f"- {TEMPLATE}"])
	withheld = (tmp_path / "runtime" / "review_claude_twin_withheld.txt").read_text(encoding="utf-8").splitlines()
	assert withheld == [doc_live, doc_template]
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "2"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "1"
	assert [line for line in result.stdout.splitlines() if "outcome=withheld_path" in line] == [
		f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path={doc_live}",
		f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path={doc_template}",
	]
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=2 mirrored=1 reason=live_edit_not_mirrored"]
	assert "Write guard blocked" not in result.stdout + result.stderr


def test_mirror_removes_an_editor_created_live_file(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	snapshot = tmp_path / "pre_editor_untracked.bin"
	snapshot.write_bytes(b"")
	_write(root, TEMPLATE, "v3 editor\n")
	_write(root, ".claude/new.md", "created by the editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "PRE_EDITOR_UNTRACKED_FILE": str(snapshot)})
	assert result.returncode == 0, result.stdout + result.stderr
	assert not (root / ".claude/new.md").exists()
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert "- .claude/new.md" not in committed.splitlines()
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path=.claude/new.md" in result.stdout
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "1"


def test_mirror_leaves_a_live_file_that_existed_before_the_editor(tmp_path: Path) -> None:
	"""A live file the snapshot lists is not deleted; the write guard still blocks it."""
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	snapshot = tmp_path / "pre_editor_untracked.bin"
	snapshot.write_bytes(b".claude/new.md\0")
	_write(root, ".claude/new.md", "pipeline state\n")
	_write(root, TEMPLATE, "v3 editor\n")
	result, _, _ = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "PRE_EDITOR_UNTRACKED_FILE": str(snapshot)})
	assert (root / ".claude/new.md").read_text(encoding="utf-8") == "pipeline state\n"
	assert "outcome=withheld_path path=.claude/new.md" not in result.stdout
	assert result.returncode != 0
	assert "path=.claude/new.md reason=claude_live_not_mirrored" in result.stdout
	assert _git(root, "rev-parse", "HEAD") == reviewed


def test_mirror_without_snapshot_leaves_an_untracked_live_file(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	_write(root, ".claude/new.md", "unknown origin\n")
	_write(root, TEMPLATE, "v3 editor\n")
	result, _, _ = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert (root / ".claude/new.md").exists()
	assert "outcome=withheld_path path=.claude/new.md" not in result.stdout
	assert result.returncode != 0


def test_unmirrored_live_pass_does_not_run_with_the_mirror_off(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	_write(root, ".claude/other.txt", "o1\n")
	_commit_pr(root, "PR adds another live file")
	_write(root, ".claude/other.txt", "o2\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "false"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert "live_edit_not_mirrored" not in result.stdout
	assert "outcome=withheld_path path=.claude/other.txt" not in result.stdout
	assert _head_file(root, ".claude/other.txt") == "o2"
	assert committed.strip() == "- .claude/other.txt"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"


def test_unmirrored_live_restore_failure_fails_closed(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	_write(root, ".claude/other.txt", "o1\n")
	reviewed = _commit_pr(root, "PR adds another live file")
	_write(root, ".claude/other.txt", "o2 not mirrored\n")
	failing_restore = '() { if [ "$1" = "restore" ]; then return 1; fi; command git "$@"; }'
	result, _, _ = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, "BASH_FUNC_git%%": failing_restore})
	assert result.returncode != 0
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=restore_failed path=.claude/other.txt" in result.stdout
	assert _commit_lines(result.stdout)[-1].startswith("REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=error ")
	assert _commit_lines(result.stdout)[-1].endswith(" reason=restore_failed")
	assert "Claude twin parity guard could not restore" in result.stdout
	assert _git(root, "rev-parse", "HEAD") == reviewed


def test_commit_step_wires_the_mirror_switch_and_hold_coverage() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.index("      - name: Commit changes\n")
	step = text[start:text.index("\n      - name: ", start + 1)]
	env_block = step[step.index("        env:\n"):step.index("        run: |")]
	for line in (
		"          REVIEW_CLAUDE_TWIN_MIRROR_ENABLED: ${{ vars.REVIEW_CLAUDE_TWIN_MIRROR_ENABLED || 'true' }}\n",
		"          CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED: ${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}\n",
		"          MERGE_LEASE_ENABLED: ${{ vars.MERGE_LEASE_ENABLED || 'true' }}\n",
	):
		assert line in env_block, line
	# The commit script carries its own defaults (§8).
	script = COMMIT_SCRIPT.read_text(encoding="utf-8")
	assert '"${REVIEW_CLAUDE_TWIN_MIRROR_ENABLED:-true}"' in script
	assert '"${CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY:-shubhodeep1/coding-workflows}"' in script


SUMMARY_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_post_editor_summary.sh"


def test_summary_lists_mirrored_paths_without_a_sandbox_marker() -> None:
	text = SUMMARY_SCRIPT.read_text(encoding="utf-8")
	start = text.index("# Claude twin mirror (issue #11344).")
	block = text[start:text.index("\nfi\n", start)]
	assert "(mirrored to the live copy" in block
	assert "review_editor_sandbox_path_excluded" not in block
	assert "REVIEW_CLAUDE_TWIN_PARITY phase=summary" in block
	assert "${claude_twin_mirror_section}" in text


# The real review-guard refuses symlinked twins itself, so these tests list the
# crafted path through a stub helper to reach the mirror's own checks.
def _stub_guard(tmp_path: Path, *paths: str) -> None:
	support = tmp_path / "support"
	support.mkdir(exist_ok=True)
	# Issue #12205: only `review-guard` lists the paths, so the implementer
	# mirror pass (`review-implementer-mirror`) does not repeat them.
	(support / SYNC_SCRIPT.name).write_text(
		"import sys\nif 'review-guard' in sys.argv:\n    pass\n" + "".join(f"    print({path!r})\n" for path in paths) + "sys.exit(0)\n", encoding="utf-8"
	)


def _commit_pr(root: Path, message: str = "PR change") -> str:
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", message)
	return _git(root, "rev-parse", "HEAD")


def test_symlinked_live_twin_is_withheld_not_written_through(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	_write(root, "outside.txt", "outside\n")
	(root / LIVE).unlink()
	(root / LIVE).symlink_to(os.path.relpath(root / "outside.txt", (root / LIVE).parent))
	reviewed = _commit_pr(root)
	_write(root, TEMPLATE, "v3 editor\n")
	_stub_guard(tmp_path, TEMPLATE)
	result, env, committed = _run_commit(tmp_path, root, base, helper=False, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / LIVE).is_symlink()
	assert (root / "outside.txt").read_text(encoding="utf-8") == "outside\n"
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert committed.strip() == WITHHELD_LINE
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld withheld=1 mirrored=0 reason=mirror_path_unsupported"]


def test_symlinked_template_is_withheld_and_restored(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	reviewed = _git(root, "rev-parse", "HEAD")
	(root / TEMPLATE).unlink()
	(root / TEMPLATE).symlink_to(os.path.relpath(root / "README.md", (root / TEMPLATE).parent))
	_stub_guard(tmp_path, TEMPLATE)
	result, env, committed = _run_commit(tmp_path, root, base, helper=False, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert not (root / TEMPLATE).is_symlink()
	assert (root / TEMPLATE).read_text(encoding="utf-8") == "v2\n"
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert committed.strip() == WITHHELD_LINE
	assert _commit_lines(result.stdout)[-1].endswith("withheld=1 mirrored=0 reason=mirror_path_unsupported")


def test_symlinked_live_parent_directory_is_withheld(tmp_path: Path) -> None:
	root, base = _repo(tmp_path)
	_write(root, "elsewhere/x.py", "x1\n")
	_write(root, "workflow-templates/.claude/linked/x.py", "x1\n")
	(root / ".claude" / "linked").symlink_to("../elsewhere")
	reviewed = _commit_pr(root)
	_write(root, "workflow-templates/.claude/linked/x.py", "x2 editor\n")
	_stub_guard(tmp_path, "workflow-templates/.claude/linked/x.py")
	result, env, committed = _run_commit(tmp_path, root, base, helper=False, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert (root / "elsewhere" / "x.py").read_text(encoding="utf-8") == "x1\n"
	assert (root / "workflow-templates/.claude/linked/x.py").read_text(encoding="utf-8") == "x1\n"
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert _commit_lines(result.stdout)[-1].endswith("withheld=1 mirrored=0 reason=mirror_path_unsupported")


@pytest.mark.parametrize(
	"listed",
	[
		pytest.param("workflow-templates/.claude/../README.md", id="traversal"),
		pytest.param("scripts/other.sh", id="outside_claude"),
	],
)
def test_traversal_or_outside_claude_path_is_never_mirrored(tmp_path: Path, listed: str) -> None:
	root, base = _repo(tmp_path)
	_write(root, TEMPLATE, "v3 editor\n")
	_stub_guard(tmp_path, listed)
	result, env, _ = _run_commit(tmp_path, root, base, helper=False, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "outcome=mirrored_path" not in result.stdout
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert (root / LIVE).read_text(encoding="utf-8") == "v2\n"
	assert (root / "README.md").read_text(encoding="utf-8") == "readme\n"
	assert _commit_lines(result.stdout)[-1].endswith("withheld=0 mirrored=0 reason=invalid_path")


# --- issue #12205: mirror template edits the implementation commit brought in ---


def _impl_repo(tmp_path: Path, *, live_at_base: str = "v1\n", divergent: bool = False, exec_template: bool = False) -> tuple[Path, str, str]:
	"""Base with the pair, then a PR commit that changes only the template (PR #12177's shape)."""
	root = tmp_path / "repo"
	root.mkdir()
	_git(root, "init", "-q", "-b", "main")
	_write(root, TEMPLATE, "v1\n")
	_write(root, LIVE, live_at_base)
	_write(root, "README.md", "readme\n")
	allowlist = '{"divergent": {"%s": "intentionally different"}}\n' % HOOK if divergent else '{"divergent": {}}\n'
	_write(root, ".github/ai/claude_template_divergence.json", allowlist)
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	base = _git(root, "rev-parse", "HEAD")
	_git(root, "checkout", "-q", "-b", "ai/issue-12027")
	_write(root, TEMPLATE, "v2 implementer\n")
	if exec_template:
		(root / TEMPLATE).chmod(0o755)
	reviewed = _commit_pr(root, "AI implementation for issue #12027")
	_git(root, "remote", "add", "origin", "https://example.invalid/owner/repo.git")
	return root, base, reviewed


def _impl_line(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror ")]


def test_implementer_template_edit_is_mirrored_in_a_round_without_editor_edits(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path, exec_template=True)
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=mirrored_path path={LIVE} source=implementer" in result.stdout
	assert _impl_line(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=10252 outcome=mirrored listed=1 mirrored=1 reason=none"]
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=mirrored withheld=0 mirrored=1 reason=none"]
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, LIVE) == _head_file(root, TEMPLATE) == "v2 implementer"
	assert _ls_mode(root, TEMPLATE) == _ls_mode(root, LIVE) == "100755"
	assert (root / LIVE).read_bytes() == (root / TEMPLATE).read_bytes()
	assert TRAILER in _git(root, "log", "-1", "--format=%B").splitlines()
	assert committed.strip() == f"- {LIVE}"
	assert env["DID_COMMIT"] == "true"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "1"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert env["REVIEW_CLAUDE_TWIN_COMMITTED_HEAD"] == _git(root, "rev-parse", "HEAD")
	assert (tmp_path / "runtime" / "review_claude_twin_mirrored.txt").read_text(encoding="utf-8") == LIVE + "\n"


def test_implementer_mirror_commits_beside_an_unrelated_editor_edit(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path)
	_write(root, "README.md", "readme updated\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert sorted(committed.strip().splitlines()) == sorted([f"- {LIVE}", "- README.md"])
	assert _head_file(root, LIVE) == "v2 implementer"
	assert _head_file(root, "README.md") == "readme updated"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "1"


def _assert_today(tmp_path: Path, root: Path, base: str, reviewed: str, live: str, extra_env: dict[str, str], impl_line: str | None) -> None:
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=extra_env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "outcome=mirrored_path" not in result.stdout
	assert _impl_line(result.stdout) == ([impl_line] if impl_line else [])
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert (root / LIVE).read_text(encoding="utf-8") == live
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"
	assert env["DID_COMMIT"] == "false"
	assert _commit_lines(result.stdout)[-1].endswith(" withheld=0 mirrored=0 reason=none")
	# Same committed-files text as a run with the mirror off (today's result).
	baseline_tmp = tmp_path / "baseline"
	baseline_tmp.mkdir()
	baseline_root = baseline_tmp / "repo"
	shutil.copytree(root, baseline_root, symlinks=True)
	_, _, baseline_committed = _run_commit(baseline_tmp, baseline_root, base)
	assert committed == baseline_committed


def test_implementer_pair_that_differed_at_merge_base_is_not_mirrored(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path, live_at_base="v1 live differs\n")
	_assert_today(
		tmp_path, root, base, reviewed, "v1 live differs\n", MIRROR_ENV,
		"REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=10252 outcome=none listed=0 mirrored=0 reason=none",
	)


@pytest.mark.parametrize("via", ["base_sha", "origin_base_ref"])
def test_implementer_pair_whose_live_copy_changed_on_base_is_not_mirrored(tmp_path: Path, via: str) -> None:
	root, base, reviewed = _impl_repo(tmp_path)
	# The base branch moved on and changed the live copy (and its template).
	_git(root, "checkout", "-q", "main")
	_write(root, TEMPLATE, "v1 base\n")
	_write(root, LIVE, "v1 base\n")
	tip = _commit_pr(root, "base changes the pair")
	_git(root, "checkout", "-q", "ai/issue-12027")
	extra = dict(MIRROR_ENV)
	if via == "base_sha":
		extra["REVIEW_TWIN_PARITY_BASE_SHA"] = tip
	else:
		_git(root, "update-ref", "refs/remotes/origin/main", tip)
		extra["GITHUB_BASE_REF"] = "main"
	_assert_today(
		tmp_path, root, base, reviewed, "v1\n", extra,
		"REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=10252 outcome=none listed=0 mirrored=0 reason=none",
	)


def test_divergence_allowlisted_implementer_pair_is_not_mirrored(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path, divergent=True)
	_assert_today(
		tmp_path, root, base, reviewed, "v1\n", MIRROR_ENV,
		"REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=10252 outcome=none listed=0 mirrored=0 reason=none",
	)


@pytest.mark.parametrize(
	"override",
	[
		pytest.param({"REVIEW_CLAUDE_TWIN_MIRROR_ENABLED": "false"}, id="switch_off"),
		pytest.param({"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "other/repo"}, id="hold_not_covering"),
		pytest.param({"REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED": "false"}, id="guard_off"),
	],
)
def test_implementer_mirror_is_off_with_either_switch_or_without_the_hold(tmp_path: Path, override: dict[str, str]) -> None:
	root, base, reviewed = _impl_repo(tmp_path)
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**MIRROR_ENV, **override})
	assert result.returncode == 0, result.stdout + result.stderr
	assert _impl_line(result.stdout) == []
	assert "outcome=mirrored_path" not in result.stdout
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert (root / LIVE).read_text(encoding="utf-8") == "v1\n"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"


def test_implementer_mirror_helper_failure_keeps_todays_result(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path)
	support = tmp_path / "support"
	support.mkdir()
	(support / SYNC_SCRIPT.name).write_text("import sys\nsys.exit(2 if 'review-implementer-mirror' in sys.argv else 0)\n", encoding="utf-8")
	result, env, _ = _run_commit(tmp_path, root, base, helper=False, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _impl_line(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=implementer_mirror pr=10252 outcome=error listed=0 mirrored=0 reason=helper_error"]
	assert _commit_lines(result.stdout) == ["REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=clean withheld=0 mirrored=0 reason=none"]
	assert _git(root, "rev-parse", "HEAD") == reviewed
	assert (root / LIVE).read_text(encoding="utf-8") == "v1\n"
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "0"


def test_review_implementer_mirror_cli_lists_only_the_implementer_pair(tmp_path: Path) -> None:
	root, base, reviewed = _impl_repo(tmp_path)
	cmd = ["python3", str(SYNC_SCRIPT), "--root", str(root), "review-implementer-mirror", "--reviewed-head", reviewed, "--base", base]
	listed = subprocess.run(cmd, capture_output=True, text=True, check=False, env=_env(tmp_path), timeout=60)
	assert listed.returncode == 0, listed.stderr
	assert listed.stdout.splitlines() == [TEMPLATE]
	# review-guard does not list it (the PR left the live copy untouched).
	guard = subprocess.run(
		["python3", str(SYNC_SCRIPT), "--root", str(root), "review-guard", "--reviewed-head", reviewed, "--base", base],
		capture_output=True, text=True, check=False, env=_env(tmp_path), timeout=60,
	)
	assert guard.returncode == 0 and guard.stdout == ""
	bad = subprocess.run([*cmd[:-1], "0" * 40], capture_output=True, text=True, check=False, env=_env(tmp_path), timeout=60)
	assert bad.returncode == 2 and bad.stdout == ""


# --- Issue #12798: follow-after-merge for `.claude` commands and docs -------

FOLLOW_ENV = {**MIRROR_ENV, "CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED": "true"}
FOLLOW_REL = "commands/implement-plan-ai.md"
FOLLOW_LIVE = f".claude/{FOLLOW_REL}"
FOLLOW_TEMPLATE = f"workflow-templates/.claude/{FOLLOW_REL}"
DIVERGENT_REL = "commands/deploy-activate.md"
DIVERGENT_LIVE = f".claude/{DIVERGENT_REL}"
DIVERGENT_TEMPLATE = f"workflow-templates/.claude/{DIVERGENT_REL}"


def _follow_repo(tmp_path: Path) -> tuple[Path, str, str]:
	"""Base with a follow pair, a divergent pair and a hook pair; an ai/ PR commit changes README only."""
	root = tmp_path / "repo"
	root.mkdir()
	_git(root, "init", "-q", "-b", "main")
	for path, text in (
		(FOLLOW_TEMPLATE, "f1\n"), (FOLLOW_LIVE, "f1\n"),
		(DIVERGENT_TEMPLATE, "d1 template\n"), (DIVERGENT_LIVE, "d1 live\n"),
		(TEMPLATE, "v1\n"), (LIVE, "v1\n"), ("README.md", "readme\n"),
	):
		_write(root, path, text)
	_write(root, ".github/ai/claude_template_divergence.json", '{"divergent": {"%s": "kept apart on purpose"}}\n' % DIVERGENT_REL)
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	base = _git(root, "rev-parse", "HEAD")
	_git(root, "checkout", "-q", "-b", "ai/issue-12781")
	_write(root, "README.md", "readme pr\n")
	reviewed = _commit_pr(root, "AI implementation for issue #12781")
	_git(root, "remote", "add", "origin", "https://example.invalid/owner/repo.git")
	return root, base, reviewed


def _follow_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
	return [line for line in (result.stdout + result.stderr).splitlines() if line.startswith("CLAUDE_LIVE_FOLLOW ")]


def test_follow_normalize_replays_pr_12781_both_halves_alike(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_TEMPLATE, "f2 editor\n")
	_write(root, FOLLOW_LIVE, "f2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(root, "rev-parse", "HEAD^") == reviewed
	assert _head_file(root, FOLLOW_TEMPLATE) == "f2 editor"
	assert _head_file(root, FOLLOW_LIVE) == "f1"
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f1\n"
	assert committed.strip().splitlines() == [f"- {FOLLOW_TEMPLATE}"]
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert "outcome=withheld_path" not in result.stdout
	assert "AI-Claude-Live-Mirror" not in _git(root, "log", "-1", "--format=%B")
	follow = _follow_lines(result)
	assert f"CLAUDE_LIVE_FOLLOW phase=review action=restored path={FOLLOW_LIVE}" in follow
	assert "CLAUDE_LIVE_FOLLOW phase=review outcome=normalized moved=0 restored=1 kept=0 reason=none" in follow
	# The live copy lags its template inside the PR: listed for the summary step.
	assert (tmp_path / "runtime" / "review_claude_follow_paths.txt").read_text(encoding="utf-8") == FOLLOW_LIVE + "\n"
	assert env["REVIEW_CLAUDE_FOLLOW_PATHS_FILE"].endswith("review_claude_follow_paths.txt")


def test_follow_normalize_moves_live_only_edit_to_template(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_LIVE, "f2 live only\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, FOLLOW_TEMPLATE) == "f2 live only"
	assert _head_file(root, FOLLOW_LIVE) == "f1"
	assert committed.strip().splitlines() == [f"- {FOLLOW_TEMPLATE}"]
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert f"CLAUDE_LIVE_FOLLOW phase=review action=moved path={FOLLOW_LIVE}" in _follow_lines(result)


def test_divergent_live_edit_is_admitted_and_trailered(tmp_path: Path) -> None:
	"""#12783 replay: both halves of a divergent command are committed and the PR is held."""
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, DIVERGENT_TEMPLATE, "d2 template\n")
	_write(root, DIVERGENT_LIVE, "d2 live\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, DIVERGENT_TEMPLATE) == "d2 template"
	assert _head_file(root, DIVERGENT_LIVE) == "d2 live"
	assert sorted(committed.strip().splitlines()) == sorted([f"- {DIVERGENT_LIVE}", f"- {DIVERGENT_TEMPLATE}"])
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"
	assert f"AI-Claude-Live-Mirror: {DIVERGENT_LIVE}" in _git(root, "log", "-1", "--format=%B").splitlines()
	assert "Write guard blocked" not in result.stdout + result.stderr


def test_guarded_pair_edited_alike_is_mirrored(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, TEMPLATE, "v2 hook alike\n")
	_write(root, LIVE, "v2 hook alike\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, TEMPLATE) == _head_file(root, LIVE) == "v2 hook alike"
	assert TRAILER in _git(root, "log", "-1", "--format=%B").splitlines()
	assert env["REVIEW_CLAUDE_TWIN_MIRRORED_COUNT"] == "1"
	assert env["REVIEW_CLAUDE_TWIN_WITHHELD_COUNT"] == "0"


def test_guarded_pair_edited_differently_keeps_todays_rule(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, TEMPLATE, "v2 template\n")
	_write(root, LIVE, "v2 live\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, LIVE) == "v1"
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path={LIVE}" in result.stdout


@pytest.mark.parametrize("branch", ["ai/sync-claude-live-copies", "ai/sync-claude-live-copies-held"])
def test_follow_normalize_skips_sync_branches(tmp_path: Path, branch: str) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_LIVE, "f2 sync\n")
	_write(root, FOLLOW_TEMPLATE, "f2 sync\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env={**FOLLOW_ENV, "HEAD_REF": branch})
	assert result.returncode == 0, result.stdout + result.stderr
	# follow-normalize changes nothing; today's twin guard decides as before.
	assert _follow_lines(result) == ["CLAUDE_LIVE_FOLLOW phase=review outcome=skipped moved=0 restored=0 kept=0 reason=sync_branch"]
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path={FOLLOW_LIVE}" in result.stdout


def test_follow_normalize_does_not_skip_a_fork_named_like_the_sync_branch(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_LIVE, "f2 fork\n")
	result, env, committed = _run_commit(
		tmp_path, root, base, extra_env={**FOLLOW_ENV, "HEAD_REF": "ai/sync-claude-live-copies", "PR_HEAD_REPO": "fork/repo"},
	)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, FOLLOW_TEMPLATE) == "f2 fork"
	assert _head_file(root, FOLLOW_LIVE) == "f1"


def test_follow_switch_off_keeps_todays_withhold(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_TEMPLATE, "f2 editor\n")
	_write(root, FOLLOW_LIVE, "f2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=MIRROR_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert not _follow_lines(result)
	assert f"REVIEW_CLAUDE_TWIN_PARITY phase=commit pr=10252 outcome=withheld_path path={FOLLOW_LIVE}" in result.stdout
	assert not (tmp_path / "runtime" / "review_claude_follow_paths.txt").exists()


def test_follow_normalize_is_inactive_in_a_consumer_repository(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_LIVE, "f2 consumer\n")
	env_override = {**FOLLOW_ENV, "CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "shubhodeep1/coding-workflows"}
	result, env, committed = _run_commit(tmp_path, root, base, extra_env=env_override)
	assert result.returncode == 0, result.stdout + result.stderr
	assert not _follow_lines(result)
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f1\n"


def test_follow_normalize_keeps_a_newer_live_copy_from_a_later_sync(tmp_path: Path) -> None:
	"""A branch cut before a sync merge restores the merge-base live copy, so the merge keeps main's newer one."""
	root, base, reviewed = _follow_repo(tmp_path)
	_git(root, "checkout", "-q", "main")
	_write(root, FOLLOW_TEMPLATE, "f-main\n")
	_write(root, FOLLOW_LIVE, "f-main\n")
	new_base = _commit_pr(root, "sync: follow live copy")
	_git(root, "checkout", "-q", "ai/issue-12781")
	_write(root, FOLLOW_TEMPLATE, "f2 editor\n")
	_write(root, FOLLOW_LIVE, "f2 editor\n")
	result, env, committed = _run_commit(tmp_path, root, new_base, extra_env=FOLLOW_ENV)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _head_file(root, FOLLOW_LIVE) == "f1"
	assert not _git(root, "diff", "--name-only", f"{base}...HEAD", "--", FOLLOW_LIVE)


def _normalize(
	root: Path, base: str, *extra: str, env: dict[str, str] | None = None, phase: str = "implement", repository: str = "owner/repo",
) -> subprocess.CompletedProcess[str]:
	run_env = {**_env(root.parent), "CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "owner/repo", **(env or {})}
	return subprocess.run(
		["python3", str(SYNC_SCRIPT), "--root", str(root), "follow-normalize", "--phase", phase, "--base", base, "--repository", repository, *extra],
		cwd=root, capture_output=True, text=True, env=run_env, check=False, timeout=60,
	)


def test_follow_normalize_restores_a_live_only_deletion(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	(root / FOLLOW_LIVE).unlink()
	result = _normalize(root, base)
	assert result.returncode == 0, result.stderr
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f1\n"
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f1\n"
	assert f"CLAUDE_LIVE_FOLLOW phase=implement action=restored_deletion path={FOLLOW_LIVE}" in result.stderr


def test_follow_normalize_refuses_a_symlinked_live_copy(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, "outside.txt", "secret\n")
	(root / FOLLOW_LIVE).unlink()
	(root / FOLLOW_LIVE).symlink_to(root / "outside.txt")
	result = _normalize(root, base)
	assert result.returncode == 2
	assert result.stdout == ""
	assert "outcome=error" in result.stderr
	assert (root / FOLLOW_LIVE).is_symlink()
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f1\n"


def test_follow_normalize_rolls_back_on_a_write_error(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	other_rel = "docs/z.md"
	_write(root, f"workflow-templates/.claude/{other_rel}", "z1\n")
	_write(root, f".claude/{other_rel}", "z1\n")
	base = _commit_pr(root, "add doc pair")
	_git(root, "checkout", "-q", "-b", "ai/issue-x")
	_write(root, FOLLOW_LIVE, "f2 live\n")
	_write(root, f".claude/{other_rel}", "z2 live\n")
	(root / "workflow-templates/.claude/docs").chmod(0o555)
	try:
		# Review phase: the implement phase keeps a live-only edit (no write).
		result = _normalize(root, base, phase="review")
	finally:
		(root / "workflow-templates/.claude/docs").chmod(0o755)
	if os.geteuid() == 0:
		pytest.skip("root ignores directory permissions")
	assert result.returncode == 2, result.stderr
	assert result.stdout == ""
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f2 live\n"
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f1\n"
	assert (root / f".claude/{other_rel}").read_text(encoding="utf-8") == "z2 live\n"


def test_follow_normalize_keeps_a_pair_that_differed_at_the_merge_base(tmp_path: Path) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_git(root, "checkout", "-q", "main")
	_write(root, FOLLOW_LIVE, "f-live-different\n")
	base = _commit_pr(root, "live differs")
	_git(root, "checkout", "-q", "-b", "ai/issue-y")
	_write(root, FOLLOW_LIVE, "f-live-edit\n")
	result = _normalize(root, base)
	assert result.returncode == 0, result.stderr
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f-live-edit\n"
	assert f"CLAUDE_LIVE_FOLLOW phase=implement action=kept_pair_differed_at_base path={FOLLOW_LIVE}" in result.stderr


def test_follow_normalize_implement_keeps_a_live_only_edit_for_the_review_round(tmp_path: Path) -> None:
	"""The implement commit's scope guards match paths literally: the live-only edit stays; review moves it."""
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_LIVE, "f2 live only\n")
	result = _normalize(root, base)
	assert result.returncode == 0, result.stderr
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f2 live only\n"
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f1\n"
	assert f"CLAUDE_LIVE_FOLLOW phase=implement action=kept_live_only path={FOLLOW_LIVE}" in result.stderr
	assert "outcome=clean moved=0 restored=0 kept=1" in result.stderr
	# Once committed on the PR branch, the review round moves it to the template.
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "AI implementation for issue #1")
	result = _normalize(root, base, "--reviewed-head", _git(root, "rev-parse", "HEAD"), phase="review")
	assert result.returncode == 0, result.stderr
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f2 live only\n"
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f1\n"
	assert f"CLAUDE_LIVE_FOLLOW phase=review action=moved path={FOLLOW_LIVE}" in result.stderr


@pytest.mark.parametrize("phase", ["implement", "review"])
def test_follow_normalize_changes_nothing_in_a_consumer_repository(tmp_path: Path, phase: str) -> None:
	root, base, reviewed = _follow_repo(tmp_path)
	_write(root, FOLLOW_TEMPLATE, "f2 both\n")
	_write(root, FOLLOW_LIVE, "f2 both\n")
	result = _normalize(root, base, phase=phase, repository="consumer/repo")
	assert result.returncode == 0, result.stderr
	assert result.stdout == ""
	assert (root / FOLLOW_TEMPLATE).read_text(encoding="utf-8") == "f2 both\n"
	assert (root / FOLLOW_LIVE).read_text(encoding="utf-8") == "f2 both\n"
	assert f"CLAUDE_LIVE_FOLLOW phase={phase} outcome=skipped moved=0 restored=0 kept=0 reason=not_sync_repository" in result.stderr


def test_follow_paths_out_lists_a_live_copy_that_already_lagged_at_the_base(tmp_path: Path) -> None:
	"""An inherited pending sync (template ahead at the merge base, untouched by the PR) is listed too."""
	root, base, reviewed = _follow_repo(tmp_path)
	other_rel = "docs/pending.md"
	_git(root, "checkout", "-q", "main")
	_write(root, f"workflow-templates/.claude/{other_rel}", "p2\n")
	_write(root, f".claude/{other_rel}", "p1\n")
	base = _commit_pr(root, "template ahead, sync pending")
	_git(root, "checkout", "-q", "-b", "ai/issue-z")
	paths_out = tmp_path / "follow_paths.txt"
	result = _normalize(root, base, "--paths-out", str(paths_out), phase="review")
	assert result.returncode == 0, result.stderr
	assert paths_out.read_text(encoding="utf-8") == f".claude/{other_rel}\n"
