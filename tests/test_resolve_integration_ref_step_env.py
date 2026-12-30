"""The "Resolve integration ref" steps in plan.yml and clarify.yml hold no
``${{ }}`` expression (Refs #12593).

GitHub rejects a ``run:`` body that contains an expression once it passes
about 21,000 characters (tests/test_workflow_file_size_limit.py guards it at
18,000). These two resolver bodies are among the largest interpolated ones,
so they read the repository and commit from the runner defaults
``GITHUB_REPOSITORY`` / ``GITHUB_SHA`` instead of ``${{ github.repository }}``
/ ``${{ github.sha }}``. Both workflows run only through ``workflow_call``,
where the ``github`` context (and so these defaults) belong to the caller.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
STEP_NAME = "Resolve integration ref"
EXPECTED_ENV_KEYS = {
	"SUPPORT_REF_WORKFLOW_JOB_JSON",
	"GH_TOKEN",
	"AI_COMMENT_SIGNING_SECRET",
	"AI_COMMENT_JOB_TOKEN",
	"CI_TRIAGE_PR_BRANCH_ROUTING_ENABLED",
	"CI_TRIAGE_REISSUE_BASE_BRANCH_ROUTING_ENABLED",
	"HOLD_EVENT_NAME",
	"HOLD_COMMENT_LOGIN",
	"HOLD_COMMENT_ASSOCIATION",
}


def _resolver_step(workflow: str) -> dict:
	data = yaml.safe_load((WORKFLOWS_DIR / workflow).read_text(encoding="utf-8"))
	steps = [
		step
		for job in data["jobs"].values()
		for step in job.get("steps", [])
		if step.get("name") == STEP_NAME
	]
	assert len(steps) == 1, (workflow, len(steps))
	return steps[0]


@pytest.mark.parametrize("workflow", ("plan.yml", "clarify.yml"))
def test_resolve_integration_ref_body_has_no_expressions(workflow: str) -> None:
	step = _resolver_step(workflow)
	assert step.get("id") == "refctx", workflow
	run = step["run"]
	assert "${{" not in run, workflow
	assert '[ "${GITHUB_REPOSITORY}" = "${resolver_repo}" ]' in run, workflow
	assert 'resolver_ref="${GITHUB_SHA}"' in run, workflow
	assert 'REPO="${GITHUB_REPOSITORY}" \\' in run, workflow
	assert 'hold_repo="${GITHUB_REPOSITORY}"' in run, workflow
	assert set(step.get("env") or {}) == EXPECTED_ENV_KEYS, workflow
