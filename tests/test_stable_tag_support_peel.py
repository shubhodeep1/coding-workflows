"""Issue #11060: the trusted-support resolve steps of cs_investigate.yml,
issue_dedup_gate.yml and (issue #11620) tg_group_pool.yml peel an annotated
`stable` tag to its commit.

For a reusable workflow called at @stable, job.workflow_sha is the tag object's
SHA when `stable` is annotated, while actions/checkout lands on the peeled
commit. The resolve step must output that commit, bind it to the current
refs/tags/stable, and fail closed on a moved tag, a non-commit target or any
API error. Calls at @main, at a SHA pin and on in-repo branches make no API
call and keep the raw workflow_sha.

Each case runs the step's own `run:` body with a stub `gh` first on PATH.

Issue #11620 adds a discovery guard: every workflow step that reads
`.workflow_sha` from `toJSON(job)` and accepts `refs/tags/stable` must peel the
tag (an API read of git/ref/tags/stable followed by git/tags/), so a new
reusable workflow that copies the resolve step without the peel fails CI.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO = "shubhodeep1/coding-workflows"
TAG_SHA = "1" * 40
COMMIT_SHA = "c" * 40
OTHER_SHA = "9" * 40
REF_PATH = f"repos/{REPO}/git/ref/tags/stable"
TAG_PATH = f"repos/{REPO}/git/tags/{TAG_SHA}"

WORKFLOWS = [
	pytest.param("cs_investigate.yml", "investigate", "Resolve trusted CS support commit", "CS support", id="cs_investigate"),
	pytest.param("issue_dedup_gate.yml", "gate", "Resolve trusted gate support commit", "Issue dedup gate support", id="issue_dedup_gate"),
	pytest.param(
		"tg_group_pool.yml", "analyze", "Resolve trusted Telegram group pool support commit", "Telegram group pool support", id="tg_group_pool"
	),
]

STUB_GH = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["MOCK_GH_LOG"], "a", encoding="utf-8") as log:
	log.write(" ".join(sys.argv[1:]) + "\n")
responses = json.loads(os.environ.get("MOCK_GH_RESPONSES", "{}"))
path = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "api" else ""
if path not in responses:
	sys.stderr.write("gh: Not Found (HTTP 404)\n")
	sys.exit(1)
print(json.dumps(responses[path]))
"""

needs_tools = pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None, reason="needs bash and jq")


def _step(workflow: str, job: str, name: str) -> dict:
	data = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	return next(step for step in data["jobs"][job]["steps"] if step.get("name") == name)


def _run(
	tmp_path: Path,
	workflow: str,
	job: str,
	step_name: str,
	workflow_ref: str,
	workflow_sha: str,
	responses: dict[str, object],
	caller: str = "owner/consumer",
) -> tuple[subprocess.CompletedProcess[str], str, list[str]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(STUB_GH, encoding="utf-8")
	gh.chmod(0o755)
	log = tmp_path / "gh.log"
	log.write_text("", encoding="utf-8")
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	env = {
		"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
		"HOME": str(tmp_path),
		"WORKFLOW_JOB_JSON": json.dumps({
			"workflow_repository": REPO,
			"workflow_ref": f"{REPO}/.github/workflows/{workflow}@{workflow_ref}",
			"workflow_sha": workflow_sha,
		}),
		"CALLER_REPOSITORY": caller,
		"GH_TOKEN": "stub-token",
		"GITHUB_OUTPUT": str(output),
		"MOCK_GH_LOG": str(log),
		"MOCK_GH_RESPONSES": json.dumps(responses),
	}
	body = _step(workflow, job, step_name)["run"]
	result = subprocess.run(
		["bash", "--noprofile", "--norc", "-c", body],
		env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
	)
	calls = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
	return result, output.read_text(encoding="utf-8"), calls


@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
def test_resolve_step_reads_the_stable_tag_with_the_job_token(workflow: str, job: str, step_name: str, prefix: str) -> None:
	step = _step(workflow, job, step_name)
	assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
	assert "${{" not in step["run"]
	assert f"{prefix} stable tag moved during this run" in step["run"]


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
def test_annotated_stable_tag_is_peeled_to_its_commit(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str) -> None:
	responses = {
		REF_PATH: {"object": {"type": "tag", "sha": TAG_SHA}},
		TAG_PATH: {"object": {"type": "commit", "sha": COMMIT_SHA}},
	}
	result, output, calls = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode == 0, result.stdout + result.stderr
	assert output == f"support_sha={COMMIT_SHA}\n"
	assert calls == [f"api {REF_PATH}", f"api {TAG_PATH}"]


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
def test_lightweight_stable_tag_keeps_the_commit(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str) -> None:
	responses = {REF_PATH: {"object": {"type": "commit", "sha": COMMIT_SHA}}}
	result, output, calls = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", COMMIT_SHA, responses)
	assert result.returncode == 0, result.stdout + result.stderr
	assert output == f"support_sha={COMMIT_SHA}\n"
	assert calls == [f"api {REF_PATH}"]


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize("ref_type", ["tag", "commit"])
def test_moved_stable_tag_fails_closed(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, ref_type: str) -> None:
	responses = {
		REF_PATH: {"object": {"type": ref_type, "sha": OTHER_SHA}},
		f"repos/{REPO}/git/tags/{OTHER_SHA}": {"object": {"type": "commit", "sha": COMMIT_SHA}},
	}
	result, output, calls = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode != 0
	assert f"::error::{prefix} stable tag moved during this run" in result.stdout
	assert output == ""
	assert calls == [f"api {REF_PATH}"]


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize(
	"peeled",
	[
		{"type": "tree", "sha": COMMIT_SHA},
		{"type": "blob", "sha": COMMIT_SHA},
		{"type": "tag", "sha": COMMIT_SHA},
		{"type": "commit", "sha": "not-a-sha"},
		{"type": "commit"},
	],
)
def test_tag_object_pointing_at_a_non_commit_fails_closed(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, peeled: dict) -> None:
	responses = {
		REF_PATH: {"object": {"type": "tag", "sha": TAG_SHA}},
		TAG_PATH: {"object": peeled},
	}
	result, output, _ = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode != 0
	assert f"::error::{prefix} stable tag is not a commit." in result.stdout
	assert output == ""


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize("ref_type", ["tree", "blob", ""])
def test_stable_ref_to_a_non_commit_fails_closed(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, ref_type: str) -> None:
	responses = {REF_PATH: {"object": {"type": ref_type, "sha": TAG_SHA}}}
	result, output, _ = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode != 0
	assert f"::error::{prefix} stable tag is not a commit." in result.stdout
	assert output == ""


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
def test_stable_ref_api_failure_fails_closed(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str) -> None:
	result, output, calls = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, {})
	assert result.returncode != 0
	assert f"::error::{prefix} stable tag is unavailable." in result.stdout
	assert output == ""
	assert calls == [f"api {REF_PATH}"]


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
def test_annotated_tag_api_failure_fails_closed(tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str) -> None:
	responses = {REF_PATH: {"object": {"type": "tag", "sha": TAG_SHA}}}
	result, output, _ = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode != 0
	assert f"::error::{prefix} annotated stable tag is unavailable." in result.stdout
	assert output == ""


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize(
	("workflow_ref", "caller"),
	[
		("refs/heads/main", "owner/consumer"),
		(COMMIT_SHA, "owner/consumer"),
		("refs/heads/feature", REPO),
	],
)
def test_main_pin_and_in_repo_branch_are_unchanged(
	tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, workflow_ref: str, caller: str
) -> None:
	result, output, calls = _run(tmp_path, workflow, job, step_name, workflow_ref, COMMIT_SHA, {}, caller)
	assert result.returncode == 0, result.stdout + result.stderr
	assert output == f"support_sha={COMMIT_SHA}\n"
	assert calls == []


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize(
	("workflow_ref", "caller"),
	[
		("refs/tags/other", "owner/consumer"),
		("refs/heads/feature", "owner/consumer"),
		(OTHER_SHA, "owner/consumer"),
	],
)
def test_unapproved_refs_still_fail_without_api_calls(
	tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, workflow_ref: str, caller: str
) -> None:
	responses = {REF_PATH: {"object": {"type": "commit", "sha": COMMIT_SHA}}}
	result, output, calls = _run(tmp_path, workflow, job, step_name, workflow_ref, COMMIT_SHA, responses, caller)
	assert result.returncode != 0
	assert f"::error::{prefix} workflow identity is unapproved." in result.stdout
	assert output == ""
	assert calls == []


def test_dedup_gate_support_ref_still_matches_the_raw_workflow_sha() -> None:
	body = _step("issue_dedup_gate.yml", "gate", "Validate inputs")["run"]
	assert "support_sha=\"$(jq -r '.workflow_sha // \"\"' <<< \"${WORKFLOW_JOB_JSON}\")\"" in body
	assert '[ "${SUPPORT_REF}" != "${support_sha}" ]' in body
	assert "gh " not in body


@needs_tools
@pytest.mark.parametrize(("workflow", "job", "step_name", "prefix"), WORKFLOWS)
@pytest.mark.parametrize("ref_object", [{"type": "tag"}, {"type": "tag", "sha": ""}, {"type": "commit", "sha": "not-a-sha"}])
def test_stable_ref_without_a_valid_sha_is_not_reported_as_moved(
	tmp_path: Path, workflow: str, job: str, step_name: str, prefix: str, ref_object: dict
) -> None:
	responses = {REF_PATH: {"object": ref_object}}
	result, output, calls = _run(tmp_path, workflow, job, step_name, "refs/tags/stable", TAG_SHA, responses)
	assert result.returncode != 0
	assert f"::error::{prefix} stable tag ref response is invalid" in result.stdout
	assert "moved during this run" not in result.stdout
	assert output == ""
	assert calls == [f"api {REF_PATH}"]


# Issue #11620: the read of refs/tags/stable (a plain `gh api` call, or the
# gh_api_retry wrapper review_autofix.yml uses) must come before the
# tag-object read of git/tags/<sha>.
_STABLE_REF_READ = re.compile(r"\bgh(?:\s+api|_api_retry)\s+[\"']?repos/shubhodeep1/coding-workflows/git/ref/tags/stable\b")
# The tag-object read itself (not just the text `git/tags/` in a comment or message).
_TAG_OBJECT_READ = re.compile(r"\bgh(?:\s+api|_api_retry)\s+[\"']?repos/shubhodeep1/coding-workflows/git/tags/")


def _stable_resolve_steps() -> dict[tuple[str, str, str], str]:
	"""Every step that reads .workflow_sha from toJSON(job) and accepts refs/tags/stable."""
	found: dict[tuple[str, str, str], str] = {}
	workflows_dir = REPO_ROOT / ".github" / "workflows"
	for path in sorted([*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")]):
		data = yaml.safe_load(path.read_text(encoding="utf-8"))
		if not isinstance(data, dict):
			continue
		for job_id, job in (data.get("jobs") or {}).items():
			if not isinstance(job, dict):
				continue
			for step in job.get("steps") or []:
				if not isinstance(step, dict):
					continue
				run = step.get("run")
				env = step.get("env")
				if not isinstance(run, str) or not isinstance(env, dict):
					continue
				if not any("toJSON(job)" in str(value) for value in env.values()):
					continue
				if ".workflow_sha" in run and "refs/tags/stable" in run:
					found[(path.name, str(job_id), str(step.get("name") or step.get("id") or ""))] = run
	return found


def test_every_stable_resolve_step_peels_the_tag() -> None:
	steps = _stable_resolve_steps()
	assert steps, "no stable resolve step found; the discovery scan is broken"
	for (workflow, job, name), run in steps.items():
		# Drop full-line shell comments so commented-out peel text is not counted
		# as an API read; inline `#` (e.g. `${#var}`, quoted text) is left alone.
		run = "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))
		match = _STABLE_REF_READ.search(run)
		assert match and _TAG_OBJECT_READ.search(run, match.end()), (
			f"{workflow} job {job} step {name!r} accepts refs/tags/stable from job.workflow_sha but does not peel the "
			"annotated tag (read git/ref/tags/stable, then git/tags/<sha>); port the #11060 peel and add it to WORKFLOWS"
		)
	for param in WORKFLOWS:
		workflow, job, name, _ = param.values
		assert (workflow, job, name) in steps, f"WORKFLOWS entry {workflow} job {job} step {name!r} is not a stable resolve step"
