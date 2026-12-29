"""Regression tests for the review-issue ledger cache path contract.

actions/cache hashes the raw ``path`` list into the cache *version*, and a
restore only matches a save whose key AND version agree. Issue #3965's cycle-5
fix PR (#4077) looped through 13 same-head partial-finalize runs because the
cache paths embedded the per-run workspace directory
(``<runner.temp>/workspaces/<pr>-<run_id>-<run_attempt>/...``), so every run
computed a fresh version, logged ``Cache not found for input keys``, restored
nothing, and restarted at ``resume_round=1``; the ``REVIEW_MAX_RESUME_ROUNDS``
bound never tripped.

These tests pin the fix: every ledger cache step uses one run-independent
staging path list, the stage-in / stage-out shell steps round-trip the
workspace state through that staging dir, and validate.yml's behavioural smoke
restore uses the identical list so it can read the review run's save.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expand_review_autofix_step_scripts  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEW_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
VALIDATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"

STABLE_CACHE_PATH_LIST = (
	"${{ runner.temp }}/review-ledger-cache/${{ github.repository }}/pr-${{ env.PR_NUMBER }}/.ai/review_issue_ledger/\n"
	"${{ runner.temp }}/review-ledger-cache/${{ github.repository }}/pr-${{ env.PR_NUMBER }}/.ai/review_runtime/\n"
	"${{ runner.temp }}/review-ledger-cache/${{ github.repository }}/pr-${{ env.PR_NUMBER }}/${{ env.REVIEW_LEDGER_PATH }}\n"
)
VALIDATE_LEDGER_PATH_EXPR = (
	"${{ vars.REVIEW_LEDGER_PATH || format('.ai/review_issue_ledger/pr-{0}.txt', "
	"steps.behavioural_smoke_pr.outputs.pr_number) }}"
)
WORKSPACE_PATH_EXPR = "${{ steps.workspace_state.outputs.workspace_path }}"
# #12447: the two review stage-out step bodies live in scripts/ and read the
# workspace path from this step env: entry instead of WORKSPACE_PATH_EXPR.
REVIEW_STAGE_OUT_WORKSPACE_ENV = "REVIEW_LEDGER_STAGE_OUT_WORKSPACE_PATH"
VALIDATE_PR_NUMBER_EXPR = "${{ steps.behavioural_smoke_pr.outputs.pr_number }}"
VALIDATE_HINTS_HASH_EXPR = (
	"${{ hashFiles('docker-compose*.yml', 'compose*.yml', '**/Dockerfile', '**/Dockerfile.*', "
	"'**/package.json', '**/pyproject.toml', '**/requirements*.txt', '**/go.mod', '**/Cargo.toml') }}"
)
VALIDATE_HINTS_CACHE_PATH = (
	"${{ runner.temp }}/validate-hints-cache/${{ github.repository }}/"
	f"{VALIDATE_HINTS_HASH_EXPR}/.ai/validate-hints-cache"
)
TEST_REPOSITORY = "shubhodeep1/coding-workflows"
TEST_PR_NUMBER = "4077"
TEST_VALIDATE_HINTS_HASH = "validate-hints-fingerprint"
RUN_SCOPED_MARKERS = (
	"workspace_path",
	"github.run_id",
	"github.run_attempt",
	"GITHUB_RUN_ID",
	"GITHUB_RUN_ATTEMPT",
)

REVIEW_RESTORE_STEP = "Restore review-issue ledger"
REVIEW_STAGE_IN_STEP = "Stage restored review-issue ledger into workspace"
REVIEW_RESUME_RESTORE_STEP = "Restore same-head partial resume state"
REVIEW_EARLY_STAGE_OUT_STEP = "Stage review-issue ledger for cache save"
REVIEW_EARLY_SAVE_STEP = "Save review-issue ledger"
REVIEW_LATE_STAGE_OUT_STEP = "Stage review-issue ledger for partial finalize cache save"
REVIEW_LATE_SAVE_STEP = "Save review-issue ledger after partial finalize"
VALIDATE_RESTORE_STEP = "Restore behavioural smoke runtime cache"
VALIDATE_STAGE_IN_STEP = "Stage restored behavioural smoke runtime cache into workspace"
VALIDATE_HINTS_RESTORE_STEP = "Restore validate hints cache"
VALIDATE_HINTS_STAGE_IN_STEP = "Stage restored validate hints cache into workspace"
VALIDATE_HINTS_STAGE_OUT_STEP = "Stage validate hints cache for save"


def _job_steps(path: Path) -> list[dict[str, object]]:
	doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
	jobs = doc.get("jobs") or {}
	assert isinstance(jobs, dict)
	steps: list[dict[str, object]] = []
	for job in jobs.values():
		if isinstance(job, dict):
			for step in job.get("steps") or []:
				if isinstance(step, dict):
					steps.append(step)
	return steps


def _step(path: Path, step_name: str) -> dict[str, object]:
	for step in _job_steps(path):
		if step.get("name") == step_name:
			return step
	raise AssertionError(f"Step not found in {path.name}: {step_name}")


def _step_index(path: Path, step_name: str) -> int:
	for idx, step in enumerate(_job_steps(path)):
		if step.get("name") == step_name:
			return idx
	raise AssertionError(f"Step not found in {path.name}: {step_name}")


def _cache_path(step: dict[str, object]) -> str:
	with_block = step.get("with")
	assert isinstance(with_block, dict), step.get("name")
	return str(with_block.get("path", ""))


def test_review_ledger_cache_steps_share_one_run_independent_path_list() -> None:
	for step_name in (REVIEW_RESTORE_STEP, REVIEW_EARLY_SAVE_STEP, REVIEW_LATE_SAVE_STEP):
		cache_path = _cache_path(_step(REVIEW_WORKFLOW, step_name))
		assert cache_path == STABLE_CACHE_PATH_LIST, step_name
		for marker in RUN_SCOPED_MARKERS:
			assert marker not in cache_path, f"{step_name} cache path is run-scoped via {marker!r}"


def test_validate_behavioural_smoke_restore_uses_the_same_path_list() -> None:
	# The PR-number source differs (validate resolves it from the tracking
	# issue), but the expanded list must match review_autofix.yml's save
	# byte-for-byte or the cache version differs and the restore never hits.
	expected = STABLE_CACHE_PATH_LIST.replace("${{ env.PR_NUMBER }}", VALIDATE_PR_NUMBER_EXPR).replace(
		"${{ env.REVIEW_LEDGER_PATH }}", VALIDATE_LEDGER_PATH_EXPR
	)
	cache_path = _cache_path(_step(VALIDATE_WORKFLOW, VALIDATE_RESTORE_STEP))
	assert cache_path == expected
	for marker in RUN_SCOPED_MARKERS:
		assert marker not in cache_path, f"validate restore cache path is run-scoped via {marker!r}"


def test_validate_hints_cache_uses_a_run_independent_fingerprint_path() -> None:
	cache_path = _cache_path(_step(VALIDATE_WORKFLOW, VALIDATE_HINTS_RESTORE_STEP))
	assert cache_path == VALIDATE_HINTS_CACHE_PATH
	for marker in RUN_SCOPED_MARKERS:
		assert marker not in cache_path, f"validate hints cache path is run-scoped via {marker!r}"


def test_review_stage_steps_are_ordered_and_gated_like_their_cache_steps() -> None:
	restore_idx = _step_index(REVIEW_WORKFLOW, REVIEW_RESTORE_STEP)
	stage_in_idx = _step_index(REVIEW_WORKFLOW, REVIEW_STAGE_IN_STEP)
	resume_idx = _step_index(REVIEW_WORKFLOW, REVIEW_RESUME_RESTORE_STEP)
	assert restore_idx < stage_in_idx < resume_idx, "stage-in must sit between the cache restore and the same-head resume restore"

	for stage_name, save_name in (
		(REVIEW_EARLY_STAGE_OUT_STEP, REVIEW_EARLY_SAVE_STEP),
		(REVIEW_LATE_STAGE_OUT_STEP, REVIEW_LATE_SAVE_STEP),
	):
		stage_step = _step(REVIEW_WORKFLOW, stage_name)
		save_step = _step(REVIEW_WORKFLOW, save_name)
		assert _step_index(REVIEW_WORKFLOW, stage_name) + 1 == _step_index(REVIEW_WORKFLOW, save_name), stage_name
		assert stage_step.get("if") == save_step.get("if"), f"{stage_name} must run exactly when {save_name} runs"
		assert stage_step.get("continue-on-error") is True
		assert (stage_step.get("env") or {}).get(REVIEW_STAGE_OUT_WORKSPACE_ENV) == WORKSPACE_PATH_EXPR, stage_name

	stage_in_step = _step(REVIEW_WORKFLOW, REVIEW_STAGE_IN_STEP)
	restore_step = _step(REVIEW_WORKFLOW, REVIEW_RESTORE_STEP)
	assert stage_in_step.get("if") == restore_step.get("if")
	assert stage_in_step.get("continue-on-error") is True

	validate_stage_in = _step(VALIDATE_WORKFLOW, VALIDATE_STAGE_IN_STEP)
	validate_restore = _step(VALIDATE_WORKFLOW, VALIDATE_RESTORE_STEP)
	assert _step_index(VALIDATE_WORKFLOW, VALIDATE_RESTORE_STEP) + 1 == _step_index(VALIDATE_WORKFLOW, VALIDATE_STAGE_IN_STEP)
	assert validate_stage_in.get("if") == validate_restore.get("if")
	assert validate_stage_in.get("continue-on-error") is True

	validate_hints_restore_idx = _step_index(VALIDATE_WORKFLOW, VALIDATE_HINTS_RESTORE_STEP)
	validate_hints_stage_in_idx = _step_index(VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_IN_STEP)
	assert validate_hints_restore_idx + 1 == validate_hints_stage_in_idx
	assert _step(VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_IN_STEP).get("continue-on-error") is True
	assert _step_index(VALIDATE_WORKFLOW, "Run workspace after_run hook") + 1 == _step_index(
		VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_OUT_STEP
	)
	assert _step(VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_OUT_STEP).get("continue-on-error") is True


def _run_step_script(step: dict[str, object], workspace: Path | str, runner_temp: Path | str, ledger_rel: str,
		extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	script = (
		expand_review_autofix_step_scripts(str(step.get("run", "")))
		.replace(WORKSPACE_PATH_EXPR, str(workspace))
		.replace(VALIDATE_PR_NUMBER_EXPR, TEST_PR_NUMBER)
		.replace(VALIDATE_HINTS_HASH_EXPR, TEST_VALIDATE_HINTS_HASH)
	)
	assert "${{" not in script, "unexpected unexpanded expression in stage script"
	env = {
		"PATH": os.environ.get("PATH", ""),
		"GITHUB_REPOSITORY": TEST_REPOSITORY,
		"PR_NUMBER": TEST_PR_NUMBER,
		"RUNNER_TEMP": str(runner_temp),
		"REVIEW_LEDGER_PATH": ledger_rel,
	}
	# Step env: entries that carry the workspace path expression (#12447).
	for env_name, env_value in (step.get("env") or {}).items():
		if env_value == WORKSPACE_PATH_EXPR:
			env[str(env_name)] = str(workspace)
	env.update(extra_env or {})
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)


def test_stage_out_then_stage_in_round_trips_ledger_state_across_workspaces() -> None:
	# Simulates two runs: run A stages its workspace state into the staging
	# dir (what actions/cache/save uploads), run B restores that staging dir
	# (what actions/cache/restore downloads) into a *different* per-run
	# workspace path. The resume marker must survive the trip so run B sees
	# resume_round=1 instead of starting fresh.
	stage_out = _step(REVIEW_WORKFLOW, REVIEW_LATE_STAGE_OUT_STEP)
	stage_in = _step(REVIEW_WORKFLOW, REVIEW_STAGE_IN_STEP)
	ledger_rel = ".ai/review_issue_ledger/pr-4077.txt"
	with tempfile.TemporaryDirectory(prefix="ledger-cache-roundtrip-") as td:
		root = Path(td)
		runner_temp = root / "_temp"
		workspace_a = runner_temp / "workspaces" / "4077-111-1"
		workspace_b = runner_temp / "workspaces" / "4077-222-1"
		marker_rel = Path(".ai/review_runtime/pr-4077/round-1/partial_finalize.json")
		(workspace_a / marker_rel).parent.mkdir(parents=True)
		(workspace_a / marker_rel).write_text('{"resume_round": 1, "head_sha": "abc"}\n', encoding="utf-8")
		(workspace_a / ledger_rel).parent.mkdir(parents=True)
		(workspace_a / ledger_rel).write_text("ledger-v1\n", encoding="utf-8")
		# Stale staging content from an earlier restore must not leak into the save.
		staging = runner_temp / "review-ledger-cache" / TEST_REPOSITORY / f"pr-{TEST_PR_NUMBER}"
		stale = staging / ".ai" / "review_runtime" / "pr-4077" / "round-9" / "stale.json"
		stale.parent.mkdir(parents=True)
		stale.write_text("{}\n", encoding="utf-8")

		out = _run_step_script(stage_out, workspace_a, runner_temp, ledger_rel)
		assert out.returncode == 0, out.stderr
		assert "REVIEW_LEDGER_CACHE_STAGE_OUT staged_entries=3" in out.stdout
		assert (staging / marker_rel).read_text(encoding="utf-8") == '{"resume_round": 1, "head_sha": "abc"}\n'
		assert (staging / ledger_rel).read_text(encoding="utf-8") == "ledger-v1\n"
		assert not stale.exists(), "stage-out must clear stale staging content before copying"

		workspace_b.mkdir(parents=True)
		inp = _run_step_script(stage_in, workspace_b, runner_temp, ledger_rel)
		assert inp.returncode == 0, inp.stderr
		assert "REVIEW_LEDGER_CACHE_STAGE_IN restored_entries=3" in inp.stdout
		assert (workspace_b / marker_rel).read_text(encoding="utf-8") == '{"resume_round": 1, "head_sha": "abc"}\n'
		assert (workspace_b / ledger_rel).read_text(encoding="utf-8") == "ledger-v1\n"


RESTORE_RESUME_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_restore_partial_resume.sh"


def _git_head_repo(path: Path, home: Path) -> tuple[str, dict[str, str]]:
	git_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": os.devnull}
	path.mkdir(parents=True, exist_ok=True)
	subprocess.run(["git", "init", "-q", str(path)], env=git_env, check=True)
	subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
		"commit", "-q", "--allow-empty", "-m", "head"], env=git_env, check=True)
	head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], env=git_env, check=True,
		capture_output=True, text=True).stdout.strip()
	return head, git_env


def test_infra_failed_round_drops_same_head_resume_state_so_next_run_is_fresh() -> None:
	"""Issue #11528: a round whose every editor attempt failed for an infra
	reason must not cache its terminal no_progress resume state. The next
	dispatch on the same head restores nothing and runs a fresh round; other
	heads' state and the workspace itself are left alone."""
	stage_in = _step(REVIEW_WORKFLOW, REVIEW_STAGE_IN_STEP)
	for stage_name in (REVIEW_EARLY_STAGE_OUT_STEP, REVIEW_LATE_STAGE_OUT_STEP):
		stage_out = _step(REVIEW_WORKFLOW, stage_name)
		assert (stage_out.get("env") or {}).get("REVIEW_INFRA_ROUND_FAILED") == "${{ steps.infra_round.outputs.infra_failed }}", stage_name
		for infra_failed in ("true", "false"):
			with tempfile.TemporaryDirectory(prefix="ledger-infra-drop-") as td:
				root = Path(td)
				runner_temp = root / "_temp"
				workspace_a = runner_temp / "workspaces" / "4077-111-1"
				workspace_b = runner_temp / "workspaces" / "4077-222-1"
				head, git_env = _git_head_repo(workspace_b, root)
				payload = ('{"head_sha": "%s", "base_ref": "main", "resume_round": 2, "resume_state": "no_progress", '
					'"resume_should_continue": false, "reason": "recoverable_failure"}\n' % head)
				same_rel = Path(".ai/review_runtime/pr-4077/round-2/partial_finalize.json")
				other_rel = Path(".ai/review_runtime/pr-4077/round-1/partial_finalize.json")
				for rel, body in ((same_rel, payload), (other_rel, payload.replace(head, "e" * 40))):
					(workspace_a / rel).parent.mkdir(parents=True, exist_ok=True)
					(workspace_a / rel).write_text(body, encoding="utf-8")
				out = _run_step_script(stage_out, workspace_a, runner_temp, "", {
					"REVIEW_INFRA_ROUND_FAILED": infra_failed, "AUTOFIX_FAILURE_HEAD_SHA": head})
				assert out.returncode == 0, out.stderr
				staging = runner_temp / "review-ledger-cache" / TEST_REPOSITORY / f"pr-{TEST_PR_NUMBER}"
				assert (workspace_a / same_rel).exists(), "the workspace itself is never edited"
				assert (staging / other_rel).exists(), "another head's state is kept"
				if infra_failed == "true":
					assert f"REVIEW_RESUME_INFRA_DROPPED pr=4077 head={head} dropped=1" in out.stdout, out.stdout
					assert not (staging / same_rel).exists()
				else:
					assert "REVIEW_RESUME_INFRA_DROPPED" not in out.stdout
					assert (staging / same_rel).exists()

				inp = _run_step_script(stage_in, workspace_b, runner_temp, "")
				assert inp.returncode == 0, inp.stderr
				github_env = root / "github_env"
				github_env.write_text("", encoding="utf-8")
				restore = subprocess.run(["bash", str(RESTORE_RESUME_SCRIPT)], cwd=workspace_b, capture_output=True, text=True,
					env={**git_env, "GITHUB_ENV": str(github_env), "PR_NUMBER": TEST_PR_NUMBER,
						"RETARGETED_BASE_REF": "main", "PYTHONDONTWRITEBYTECODE": "1"}, check=False)
				assert restore.returncode == 0, restore.stderr
				exported = github_env.read_text(encoding="utf-8")
				if infra_failed == "true":
					assert "AUTOFIX_RESUME_RESTORED=false" in exported and "AUTOFIX_RESUME_STATE=fresh" in exported, exported
					assert "AUTOFIX_RESUME_TERMINAL=false" in exported
				else:
					assert "AUTOFIX_RESUME_RESTORED=true" in exported and "AUTOFIX_RESUME_TERMINAL=true" in exported, exported


def test_stage_steps_fail_open_without_cached_state_or_runner_temp() -> None:
	stage_in = _step(REVIEW_WORKFLOW, REVIEW_STAGE_IN_STEP)
	stage_out = _step(REVIEW_WORKFLOW, REVIEW_EARLY_STAGE_OUT_STEP)
	with tempfile.TemporaryDirectory(prefix="ledger-cache-empty-") as td:
		root = Path(td)
		runner_temp = root / "_temp"
		workspace = runner_temp / "workspaces" / "4077-333-1"
		workspace.mkdir(parents=True)

		inp = _run_step_script(stage_in, workspace, runner_temp, ".ai/review_issue_ledger/pr-4077.txt")
		assert inp.returncode == 0, inp.stderr
		assert "REVIEW_LEDGER_CACHE_STAGE_IN restored_entries=0" in inp.stdout
		assert not (workspace / ".ai").exists()

		out = _run_step_script(stage_out, workspace, runner_temp, ".ai/review_issue_ledger/pr-4077.txt")
		assert out.returncode == 0, out.stderr
		assert "REVIEW_LEDGER_CACHE_STAGE_OUT staged_entries=0" in out.stdout

		no_temp = _run_step_script(stage_out, workspace, "", ".ai/review_issue_ledger/pr-4077.txt")
		assert no_temp.returncode == 0, no_temp.stderr
		assert "::warning::RUNNER_TEMP is unset" in no_temp.stdout

		no_workspace = _run_step_script(stage_out, "", runner_temp, ".ai/review_issue_ledger/pr-4077.txt")
		assert no_workspace.returncode == 0, no_workspace.stderr
		assert "::warning::workspace_path is empty" in no_workspace.stdout


def test_validate_stage_in_copies_review_runtime_into_workspace() -> None:
	stage_in = _step(VALIDATE_WORKFLOW, VALIDATE_STAGE_IN_STEP)
	with tempfile.TemporaryDirectory(prefix="validate-ledger-cache-") as td:
		root = Path(td)
		runner_temp = root / "_temp"
		workspace = runner_temp / "workspaces" / "3965-444-1"
		workspace.mkdir(parents=True)
		interim_rel = Path(".ai/review_runtime/pr-4077/round-1/judge_interim.json")
		staged = runner_temp / "review-ledger-cache" / TEST_REPOSITORY / f"pr-{TEST_PR_NUMBER}" / interim_rel
		staged.parent.mkdir(parents=True)
		staged.write_text('{"priors": []}\n', encoding="utf-8")

		result = _run_step_script(stage_in, workspace, runner_temp, "")
		assert result.returncode == 0, result.stderr
		assert "REVIEW_LEDGER_CACHE_STAGE_IN restored_entries=1" in result.stdout
		assert (workspace / interim_rel).read_text(encoding="utf-8") == '{"priors": []}\n'


def test_validate_hints_stage_steps_round_trip_across_workspaces() -> None:
	stage_in = _step(VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_IN_STEP)
	stage_out = _step(VALIDATE_WORKFLOW, VALIDATE_HINTS_STAGE_OUT_STEP)
	with tempfile.TemporaryDirectory(prefix="validate-hints-cache-") as td:
		root = Path(td)
		runner_temp = root / "_temp"
		workspace_a = runner_temp / "workspaces" / "3965-555-1"
		workspace_b = runner_temp / "workspaces" / "3965-666-1"
		staging_dir = (
			runner_temp
			/ "validate-hints-cache"
			/ TEST_REPOSITORY
			/ TEST_VALIDATE_HINTS_HASH
			/ ".ai"
			/ "validate-hints-cache"
		)
		staging_dir.mkdir(parents=True)
		(staging_dir / "hints.yml").write_text("type: cached\n", encoding="utf-8")

		workspace_a.mkdir(parents=True)
		stage_in_result = _run_step_script(stage_in, workspace_a, runner_temp, "")
		assert stage_in_result.returncode == 0, stage_in_result.stderr
		assert "VALIDATE_HINTS_CACHE_STAGE_IN restored_entries=1" in stage_in_result.stdout
		workspace_hints = workspace_a / ".ai" / "validate-hints-cache" / "hints.yml"
		assert workspace_hints.read_text(encoding="utf-8") == "type: cached\n"

		workspace_hints.write_text("type: refreshed\n", encoding="utf-8")
		(staging_dir / "stale.yml").write_text("stale: true\n", encoding="utf-8")
		stage_out_result = _run_step_script(stage_out, workspace_a, runner_temp, "")
		assert stage_out_result.returncode == 0, stage_out_result.stderr
		assert "VALIDATE_HINTS_CACHE_STAGE_OUT staged_entries=1" in stage_out_result.stdout
		assert (staging_dir / "hints.yml").read_text(encoding="utf-8") == "type: refreshed\n"
		assert not (staging_dir / "stale.yml").exists()

		workspace_b.mkdir(parents=True)
		second_stage_in_result = _run_step_script(stage_in, workspace_b, runner_temp, "")
		assert second_stage_in_result.returncode == 0, second_stage_in_result.stderr
		assert (workspace_b / ".ai" / "validate-hints-cache" / "hints.yml").read_text(encoding="utf-8") == "type: refreshed\n"


def main() -> int:
	test_review_ledger_cache_steps_share_one_run_independent_path_list()
	test_validate_behavioural_smoke_restore_uses_the_same_path_list()
	test_validate_hints_cache_uses_a_run_independent_fingerprint_path()
	test_review_stage_steps_are_ordered_and_gated_like_their_cache_steps()
	test_stage_out_then_stage_in_round_trips_ledger_state_across_workspaces()
	test_infra_failed_round_drops_same_head_resume_state_so_next_run_is_fresh()
	test_stage_steps_fail_open_without_cached_state_or_runner_temp()
	test_validate_stage_in_copies_review_runtime_into_workspace()
	test_validate_hints_stage_steps_round_trip_across_workspaces()
	print("ok")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
