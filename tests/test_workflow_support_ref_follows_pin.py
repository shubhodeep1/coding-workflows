"""Q64: consumer wrappers pin each reusable workflow to a commit
(`<file>@<sha> # stable`). The "Resolve workflow support ref" steps of the
workflows below stage their support scripts from that same commit instead of
a newer `stable`; validate.yml does the same in its own step (#7123). Every
such step is run here for a pin, a tag, look-alike identities and this
repository.

tele-funtoken-msg-scoring#4566: a pinned run must never fall back to `main`
or `stable` support code. The fallback and main-snapshot checkouts run only
for an unpinned `stable` ref, the checkout HEAD is verified, the
integration-ref resolver follows the pin and fails closed, and shared actions
are referenced by commit."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = (
	"plan.yml",
	"clarify.yml",
	"implement.yml",
	"orchestrate_clarify_respond.yml",
	"orchestrate.yml",
	"orchestrate_poll.yml",
	"check_failure_triage.yml",
	"cancel_on_pr_close.yml",
	"sync_ai_labels.yml",
	"workflow_failure_heal.yml",
)
RESOLVER_WORKFLOWS = ("plan.yml", "clarify.yml", "implement.yml", "orchestrate_clarify_respond.yml", "validate.yml")
SUPPORT_REPO = "shubhodeep1/coding-workflows"
PIN = "de7fef2fce27d8e45ff8451eeba7fb980f13ee66"


def _resolve_steps(workflow: str) -> list[dict]:
	data = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	return [
		step
		for job in data["jobs"].values()
		for step in job.get("steps", [])
		if str(step.get("name", "")).startswith("Resolve workflow support ref")
	]


def _run(step: dict, repository: str, workflow_ref: str, tmp_path: Path) -> dict[str, str]:
	env_file = tmp_path / "github_env"
	env_file.write_text("", encoding="utf-8")
	script = (
		step["run"]
		.replace("${{ github.repository }}", repository)
		.replace("${{ github.sha }}", "1" * 40)
	)
	assert "${{" not in script
	env = {
		**os.environ,
		"GITHUB_ENV": str(env_file),
		"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": workflow_ref}),
	}
	subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True, text=True)
	return dict(line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines() if "=" in line)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_support_ref_follows_the_consumer_pin(workflow: str, tmp_path: Path) -> None:
	steps = _resolve_steps(workflow)
	assert steps, workflow
	reusable = f"shubhodeep1/coding-workflows/.github/workflows/{workflow}"
	other = "validate.yml" if workflow != "validate.yml" else "plan.yml"
	for step in steps:
		assert step["env"]["SUPPORT_REF_WORKFLOW_JOB_JSON"] == "${{ toJSON(job) }}"
		cases = (
			("shubhodeep1/binance-blessings", f"{reusable}@{PIN}", PIN),
			("shubhodeep1/binance-blessings", f"{reusable}@refs/tags/stable", "stable"),
			("shubhodeep1/binance-blessings", "", "stable"),
			("shubhodeep1/binance-blessings", f"evil/coding-workflows/.github/workflows/{workflow}@{PIN}", "stable"),
			("shubhodeep1/binance-blessings", f"shubhodeep1/coding-workflows/.github/workflows/{other}@{PIN}", "stable"),
			("shubhodeep1/binance-blessings", f"{reusable}@{PIN[:-1]}", "stable"),
			("shubhodeep1/coding-workflows", f"{reusable}@{PIN}", "1" * 40),
		)
		for repository, workflow_ref, expected in cases:
			values = _run(step, repository, workflow_ref, tmp_path)
			assert len(values) == 1, (step["name"], values)
			assert list(values.values()) == [expected], (workflow, step["name"], repository, workflow_ref, values)


def _all_steps(workflow: str) -> list[dict]:
	data = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	return [step for job in data["jobs"].values() for step in job.get("steps", [])]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_pinned_runs_never_check_out_support_from_main(workflow: str) -> None:
	main_checkouts = 0
	for step in _all_steps(workflow):
		with_ = step.get("with") or {}
		if not str(step.get("uses", "")).startswith("actions/checkout@"):
			continue
		if with_.get("repository") != SUPPORT_REPO or with_.get("ref") != "main":
			continue
		main_checkouts += 1
		condition = str(step.get("if", ""))
		assert re.search(r"env\.(DUPLICATE_NOTICE_)?SCRIPT_REF == 'stable'", condition), (workflow, step["name"], condition)
	assert main_checkouts, f"{workflow} has no main support checkout left to guard; drop it from WORKFLOWS"


def _git(cwd: Path, *args: str) -> str:
	env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
	return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_pinned_support_checkout_head_is_verified(workflow: str, tmp_path: Path) -> None:
	steps = [
		step
		for step in _all_steps(workflow)
		if step.get("name") in ("Ensure workflow support source checkout", "Verify pinned workflow support checkout")
	]
	assert steps, workflow
	support = tmp_path / ".codex-workflow-src"
	support.mkdir()
	_git(support, "init", "-q")
	(support / "f").write_text("x", encoding="utf-8")
	_git(support, "add", "f")
	_git(support, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "c")
	head = _git(support, "rev-parse", "HEAD")
	for step in steps:
		script = step["run"]
		assert "${{" not in script, (workflow, step["name"])
		for script_ref, ok in ((head, True), ("2" * 40, False), ("stable", True)):
			result = subprocess.run(
				["bash", "-c", script],
				cwd=tmp_path,
				env={**os.environ, "SCRIPT_REF": script_ref, "GIT_CONFIG_GLOBAL": os.devnull},
				capture_output=True,
				text=True,
			)
			assert (result.returncode == 0) == ok, (workflow, step["name"], script_ref, result.stdout, result.stderr)
			if not ok:
				assert "does not match the pinned commit" in result.stdout + result.stderr


def _resolver_step(workflow: str) -> dict:
	steps = [step for step in _all_steps(workflow) if "resolver_ref_pinned=false" in str(step.get("run", ""))]
	assert len(steps) == 1, workflow
	return steps[0]


def _run_resolver(step: dict, workflow_ref: str, routing: str, tmp_path: Path) -> subprocess.CompletedProcess:
	# A git that always fails: staging the resolver can never succeed.
	fake_bin = tmp_path / "bin"
	fake_bin.mkdir(exist_ok=True)
	fake_git = fake_bin / "git"
	fake_git.write_text("#!/bin/sh\necho 'fatal: simulated clone failure' >&2\nexit 128\n", encoding="utf-8")
	fake_git.chmod(0o755)
	# Issue #12861: each clone is tried 3 times with 5 s / 15 s waits; a stub
	# sleep keeps this always-failing git from really waiting.
	fake_sleep = fake_bin / "sleep"
	fake_sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	fake_sleep.chmod(0o755)
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	script = step["run"].replace("${{ github.repository }}", "shubhodeep1/binance-blessings").replace("${{ github.sha }}", "1" * 40)
	assert "${{" not in script
	env = {
		**os.environ,
		# plan.yml and clarify.yml read the runner defaults instead of
		# ${{ github.repository }} / ${{ github.sha }} (Refs #12593); set them
		# so CI's own GITHUB_REPOSITORY does not take the self-repo branch.
		"GITHUB_REPOSITORY": "shubhodeep1/binance-blessings",
		"GITHUB_SHA": "1" * 40,
		"PATH": f"{fake_bin}:{os.environ['PATH']}",
		"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": workflow_ref}),
		"CI_TRIAGE_PR_BRANCH_ROUTING_ENABLED": routing,
		"GH_TOKEN": "test-token",
		"ISSUE_NUMBER": "5",
		"TRACKING_ISSUE": "5",
		"GITHUB_OUTPUT": str(output),
		"RUNNER_TEMP": str(tmp_path),
		"GITHUB_RUN_ID": "1",
		"GITHUB_RUN_ATTEMPT": "1",
	}
	return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("workflow", RESOLVER_WORKFLOWS)
def test_integration_resolver_follows_the_pin_and_fails_closed(workflow: str, tmp_path: Path) -> None:
	step = _resolver_step(workflow)
	assert step["env"]["SUPPORT_REF_WORKFLOW_JOB_JSON"] == "${{ toJSON(job) }}"
	reusable = f"{SUPPORT_REPO}/.github/workflows/{workflow}"
	(tmp_path / "pinned").mkdir()
	(tmp_path / "unpinned").mkdir()
	pinned = _run_resolver(step, f"{reusable}@{PIN}", "false", tmp_path / "pinned")
	assert pinned.returncode != 0, (pinned.stdout, pinned.stderr)
	assert f"pinned_ref={PIN}" in pinned.stdout + pinned.stderr
	unpinned = _run_resolver(step, f"{reusable}@refs/tags/stable", "false", tmp_path / "unpinned")
	assert unpinned.returncode == 0, (unpinned.stdout, unpinned.stderr)
	assert "pinned_ref=" not in unpinned.stdout + unpinned.stderr
	assert "ref=" in (tmp_path / "unpinned" / "github_output").read_text(encoding="utf-8")


def test_shared_actions_are_referenced_by_commit() -> None:
	# validate.yml's setup-runtime moves to the commit carrying the pinned
	# install-codex reference in a follow-up; nothing else may use a moving ref.
	allowed = {("validate.yml", "setup-runtime@stable")}
	paths = sorted((ROOT / ".github" / "workflows").glob("*.yml")) + sorted((ROOT / ".github" / "actions").glob("*/action.yml"))
	offenders = []
	for path in paths:
		for match in re.finditer(r"uses:\s*shubhodeep1/coding-workflows/\.github/actions/([\w.-]+@[\w./-]+)", path.read_text(encoding="utf-8")):
			ref = match.group(1)
			if re.fullmatch(r"[\w.-]+@[0-9a-f]{40}", ref):
				continue
			if (path.name, ref) in allowed:
				continue
			offenders.append(f"{path.relative_to(ROOT)}: {ref}")
	assert not offenders, offenders


def test_integration_resolver_names_the_pin_on_the_default_routing_path(tmp_path: Path) -> None:
	# CI-triage routing defaults on; the pinned-run log line still carries the pin.
	for workflow in RESOLVER_WORKFLOWS:
		step = _resolver_step(workflow)
		run_dir = tmp_path / workflow
		run_dir.mkdir()
		reusable = f"{SUPPORT_REPO}/.github/workflows/{workflow}"
		result = _run_resolver(step, f"{reusable}@{PIN}", "true", run_dir)
		assert result.returncode != 0, (workflow, result.stdout, result.stderr)
		output = result.stdout + result.stderr
		assert "ci_triage_routing=on" in output and f"pinned_ref={PIN}" in output, (workflow, output)


_SUPPORT_CHECKOUT_REFS = {
	"${{ env.SCRIPT_REF }}": "SCRIPT_REF",
	"${{ env.DUPLICATE_NOTICE_SCRIPT_REF }}": "DUPLICATE_NOTICE_SCRIPT_REF",
}


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_every_support_checkout_is_verified_before_use(workflow: str) -> None:
	# The first step after a support checkout that reads .codex-workflow-src must
	# compare its HEAD with a pinned ref, so no job runs unverified support code.
	data = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	checked = 0
	for job_name, job in data["jobs"].items():
		steps = job.get("steps", [])
		for index, step in enumerate(steps):
			with_ = step.get("with") or {}
			if not str(step.get("uses", "")).startswith("actions/checkout@") or with_.get("repository") != SUPPORT_REPO:
				continue
			variable = _SUPPORT_CHECKOUT_REFS.get(str(with_.get("ref", "")))
			if variable is None or with_.get("path") != ".codex-workflow-src":
				continue
			user = next(
				(later for later in steps[index + 1 :] if not str(later.get("uses", "")).startswith("actions/checkout@") and ".codex-workflow-src" in str(later.get("run", ""))),
				None,
			)
			assert user is not None, (workflow, job_name, step.get("name"))
			script = str(user["run"])
			assert '=~ ^[0-9a-f]{40}$ ]]' in script and "git -C .codex-workflow-src rev-parse HEAD" in script and f'"${{{variable}' in script, (workflow, job_name, step.get("name"), user.get("name"))
			checked += 1
	assert checked, workflow


def test_gh_api_retry_bootstrap_fetches_the_pinned_commit() -> None:
	# The pre-support gh_api_retry helper follows the pin as well; a pinned run
	# fetches the commit itself and checks FETCH_HEAD before reading the helper.
	for workflow in ("implement.yml", "validate.yml", "orchestrate_clarify_respond.yml", "security-audit.yml", "review_autofix.yml", "issue_pr_status.yml"):
		text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
		start = text.index("      - name: Bootstrap GitHub API retry helper\n")
		step = text[start : text.index("\n      - name: ", start + 10)]
		assert "SUPPORT_REF_WORKFLOW_JOB_JSON: ${{ toJSON(job) }}" in step, workflow
		assert 'fetch -q --no-tags --depth 1 --filter=blob:none origin "${ghr_pin}"' in step, workflow
		assert '[ "$(git -C "${ghr_dir}/src" rev-parse FETCH_HEAD 2>/dev/null)" = "${ghr_pin}" ]' in step, workflow


# Phase 1 of docs/plans/pin-promote-cycle-to-candidate-plan.md: in this
# repository, a run whose job workflow_ref is exactly
# `<this file>@refs/heads/promote-candidate` takes support code from that
# branch's tip, but only when the branches API reports it protected. Every
# other ref (look-alikes, other files, @main, consumer pins) keeps its source.
PROMOTE_CANDIDATE_WORKFLOWS = tuple(workflow for workflow in WORKFLOWS if workflow != "sync_ai_labels.yml")
ALL_PROMOTE_CANDIDATE_WORKFLOWS = PROMOTE_CANDIDATE_WORKFLOWS + (
	"issue_pr_status.yml",
	"memory_maintenance.yml",
	"review_autofix.yml",
	"validate.yml",
)
PC_TIP = "a" * 40
MAIN_TIP = "b" * 40
GITHUB_SHA = "1" * 40
PC_PROTECTED = json.dumps({"protected": True, "commit": {"sha": PC_TIP}})
PC_UNPROTECTED = json.dumps({"protected": False, "commit": {"sha": PC_TIP}})
PC_BAD_SHA = json.dumps({"protected": True, "commit": {"sha": "not-a-sha"}})
MAIN_PROTECTED = json.dumps({"protected": True, "commit": {"sha": MAIN_TIP}})


def _fake_gh(tmp_path: Path) -> Path:
	bin_dir = tmp_path / "fake-gh-bin"
	bin_dir.mkdir(exist_ok=True)
	fake = bin_dir / "gh"
	fake.write_text(
		"#!/bin/sh\n"
		'printf \'%s\\n\' "$*" >> "${FAKE_GH_LOG}"\n'
		'case "$*" in\n'
		'  *repos/shubhodeep1/coding-workflows/branches/promote-candidate*)\n'
		'    [ "${MOCK_PC_RC:-0}" = 0 ] || exit "${MOCK_PC_RC}"; printf \'%s\\n\' "${MOCK_PC_JSON:-}" ;;\n'
		'  *repos/shubhodeep1/coding-workflows/branches/main*)\n'
		# MOCK_MAIN_FAIL_TIMES: the first N main reads fail (#11311); the log
		# line above already counts the current read.
		'    [ "$(grep -c branches/main "${FAKE_GH_LOG}")" -gt "${MOCK_MAIN_FAIL_TIMES:-0}" ] || exit 1\n'
		'    printf \'%s\\n\' "${MOCK_MAIN_JSON:-}" ;;\n'
		"  *) exit 1 ;;\n"
		"esac\n",
		encoding="utf-8",
	)
	fake.chmod(0o755)
	return bin_dir


def _run_script(script: str, tmp_path: Path, env_extra: dict[str, str], pc_json: str = PC_PROTECTED, pc_rc: int = 0):
	env_file = tmp_path / "github_env"
	out_file = tmp_path / "github_output"
	gh_log = tmp_path / "gh_calls.log"
	for path in (env_file, out_file, gh_log):
		path.write_text("", encoding="utf-8")
	env = {k: v for k, v in os.environ.items() if k != "GH_API_RETRY_HELPERS"}
	env.update(
		{
			"PATH": f"{_fake_gh(tmp_path)}:{os.environ['PATH']}",
			"GITHUB_ENV": str(env_file),
			"GITHUB_OUTPUT": str(out_file),
			"FAKE_GH_LOG": str(gh_log),
			"MOCK_PC_JSON": pc_json,
			"MOCK_PC_RC": str(pc_rc),
			"MOCK_MAIN_JSON": MAIN_PROTECTED,
			"GH_TOKEN": "test-token",
		}
	)
	env.update(env_extra)
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
	env_values = dict(line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines() if "=" in line)
	outputs = dict(line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line)
	calls = [line for line in gh_log.read_text(encoding="utf-8").splitlines() if line]
	return result, env_values, outputs, calls


def _substitute(script: str, repository: str) -> str:
	script = script.replace("${{ github.repository }}", repository).replace("${{ github.sha }}", GITHUB_SHA)
	assert "${{" not in script
	return script


def _step(workflow: str, name: str) -> dict:
	steps = [step for step in _all_steps(workflow) if step.get("name") == name]
	assert len(steps) == 1, (workflow, name, len(steps))
	return steps[0]


def _ref(workflow: str, ref: str) -> str:
	return f"{SUPPORT_REPO}/.github/workflows/{workflow}@{ref}"


def _look_alikes(workflow: str) -> tuple[str, ...]:
	other = "plan.yml" if workflow != "plan.yml" else "clarify.yml"
	return (
		_ref(workflow, "refs/heads/promote-candidate-x"),
		_ref(workflow, "refs/heads/promote-candidate/x"),
		_ref(other, "refs/heads/promote-candidate"),
		f"evil/coding-workflows/.github/workflows/{workflow}@refs/heads/promote-candidate",
	)


@pytest.mark.parametrize("workflow", PROMOTE_CANDIDATE_WORKFLOWS)
def test_support_ref_follows_protected_promote_candidate(workflow: str, tmp_path: Path) -> None:
	steps = _resolve_steps(workflow)
	assert steps, workflow
	exact = _ref(workflow, "refs/heads/promote-candidate")
	for step in steps:
		assert step["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT || github.token }}", (workflow, step["name"])
		self_script = _substitute(step["run"], SUPPORT_REPO)
		consumer_script = _substitute(step["run"], "shubhodeep1/binance-blessings")

		def run(script: str, workflow_ref: str, **kwargs):
			result, values, _outputs, calls = _run_script(
				script, tmp_path, {"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": workflow_ref})}, **kwargs
			)
			assert result.returncode == 0, (workflow, step["name"], result.stdout, result.stderr)
			assert len(values) == 1, (workflow, step["name"], values)
			return list(values.values())[0], result.stdout, calls

		value, stdout, calls = run(self_script, exact)
		assert value == PC_TIP, (workflow, step["name"])
		assert f"SUPPORT_REF source=promote_candidate sha={PC_TIP}" in stdout
		assert len(calls) == 1 and "branches/promote-candidate" in calls[0]
		for kwargs in ({"pc_json": PC_UNPROTECTED}, {"pc_json": PC_BAD_SHA}, {"pc_json": "", "pc_rc": 1}):
			value, stdout, _calls = run(self_script, exact, **kwargs)
			assert value == GITHUB_SHA, (workflow, step["name"], kwargs)
			assert "SUPPORT_REF source=promote_candidate_unprotected" in stdout
		for workflow_ref in _look_alikes(workflow) + (_ref(workflow, "refs/heads/main"), _ref(workflow, PIN)):
			value, stdout, calls = run(self_script, workflow_ref)
			assert value == GITHUB_SHA, (workflow, step["name"], workflow_ref)
			assert calls == [] and "source=promote_candidate" not in stdout, (workflow, workflow_ref)
		value, _stdout, calls = run(consumer_script, _ref(workflow, PIN))
		assert value == PIN and calls == []
		value, _stdout, calls = run(consumer_script, exact)
		assert value == "stable" and calls == []


def _review_gate_job_json(workflow_ref: str) -> str:
	return json.dumps({"workflow_repository": SUPPORT_REPO, "workflow_ref": workflow_ref, "workflow_sha": "c" * 40})


def test_review_gate_takes_protected_promote_candidate_tip(tmp_path: Path) -> None:
	script = _step("review_autofix.yml", "Resolve trusted review support commit")["run"]
	assert "${{" not in script
	exact = _ref("review_autofix.yml", "refs/heads/promote-candidate")

	def run(workflow_ref: str, caller: str = SUPPORT_REPO, **kwargs):
		result, _values, outputs, calls = _run_script(
			script, tmp_path, {"CALLER_REPOSITORY": caller, "WORKFLOW_JOB_JSON": _review_gate_job_json(workflow_ref)}, **kwargs
		)
		assert result.returncode == 0, (workflow_ref, result.stdout, result.stderr)
		return outputs, result.stdout, calls

	outputs, stdout, _calls = run(exact)
	assert outputs["review_support_sha"] == PC_TIP
	assert outputs["review_support_ref"] == "refs/heads/promote-candidate"
	assert f"SUPPORT_REF source=promote_candidate sha={PC_TIP}" in stdout
	outputs, stdout, _calls = run(exact, pc_json=PC_UNPROTECTED)
	assert (outputs["review_support_sha"], outputs["review_support_ref"]) == (MAIN_TIP, "refs/heads/main")
	assert "SUPPORT_REF source=promote_candidate_unprotected" in stdout
	for workflow_ref in (_ref("review_autofix.yml", "refs/heads/promote-candidate-x"), _ref("review_autofix.yml", "refs/heads/main")):
		outputs, stdout, calls = run(workflow_ref)
		assert (outputs["review_support_sha"], outputs["review_support_ref"]) == (MAIN_TIP, "refs/heads/main")
		assert not any("promote-candidate" in call for call in calls)
	outputs, _stdout, calls = run(_ref("review_autofix.yml", PIN), caller="shubhodeep1/binance-blessings")
	assert (outputs["review_support_sha"], outputs["review_support_ref"]) == (PIN, PIN)
	assert calls == []


def test_review_downstream_allowlists_accept_promote_candidate(tmp_path: Path) -> None:
	text = (ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	assert "^(refs/heads/main|refs/tags/stable|[0-9a-f]{40})$" not in text
	assert text.count("^(refs/heads/main|refs/heads/promote-candidate|refs/tags/stable|[0-9a-f]{40})$") == 7
	data = yaml.safe_load(text)
	step = next(step for step in data["jobs"]["codex-agent"]["steps"] if step.get("name") == "Resolve workflow support ref")
	for ref, ok in (("refs/heads/promote-candidate", True), ("refs/heads/promote-candidate-x", False)):
		result, values, _outputs, _calls = _run_script(
			step["run"], tmp_path, {"WORKFLOW_REPOSITORY": SUPPORT_REPO, "WORKFLOW_REF": ref, "WORKFLOW_SHA": PC_TIP}
		)
		assert (result.returncode == 0) == ok, (ref, result.stdout, result.stderr)
		if ok:
			assert values == {"SCRIPT_REF": PC_TIP}


def test_activation_support_takes_protected_promote_candidate_tip(tmp_path: Path) -> None:
	script = _step("issue_pr_status.yml", "Resolve trusted activation support commit")["run"]
	assert "${{" not in script
	exact = _ref("issue_pr_status.yml", "refs/heads/promote-candidate")

	def run(workflow_ref: str, caller: str = SUPPORT_REPO, **kwargs):
		job = json.dumps({"workflow_repository": SUPPORT_REPO, "workflow_ref": workflow_ref})
		return _run_script(script, tmp_path, {"CALLER_REPOSITORY": caller, "WORKFLOW_JOB_JSON": job}, **kwargs)

	result, _values, outputs, _calls = run(exact)
	assert result.returncode == 0 and outputs == {"support_sha": PC_TIP}, result.stderr
	assert f"SUPPORT_REF source=promote_candidate sha={PC_TIP}" in result.stdout
	result, _values, outputs, _calls = run(exact, pc_json=PC_UNPROTECTED)
	assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
	assert "SUPPORT_REF source=promote_candidate_unprotected" in result.stdout
	for workflow_ref in (_ref("issue_pr_status.yml", "refs/heads/promote-candidate/x"), _ref("issue_pr_status.yml", "refs/heads/main")):
		result, _values, outputs, calls = run(workflow_ref)
		assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
		assert not any("promote-candidate" in call for call in calls)
	result, _values, outputs, calls = run(_ref("issue_pr_status.yml", PIN), caller="shubhodeep1/binance-blessings")
	assert result.returncode == 0 and outputs == {"support_sha": PIN} and calls == []


# Issue #11311: the activation support reads retry through the bootstrapped
# gh_api_retry, and a read that still fails leaves an unverified_reason for
# the "Record unverified activation" step before the fail-closed exit.
def _stub_gh_api_retry(tmp_path: Path) -> Path:
	helper = tmp_path / "stub_gh_helpers.sh"
	helper.write_text(
		"gh_api_retry() {\n"
		"  local stub_try\n"
		"  for stub_try in $(seq 1 \"${GH_RETRY_MAX_ATTEMPTS:-5}\"); do gh api \"$@\" && return 0; done\n"
		"  return 1\n"
		"}\n",
		encoding="utf-8",
	)
	return helper


def _run_activation_support(tmp_path: Path, workflow_ref: str, caller: str = SUPPORT_REPO, **env_extra: str):
	script = _step("issue_pr_status.yml", "Resolve trusted activation support commit")["run"]
	assert "${{" not in script
	job = json.dumps({"workflow_repository": SUPPORT_REPO, "workflow_ref": workflow_ref})
	step_env = _step("issue_pr_status.yml", "Resolve trusted activation support commit")["env"]
	env = {"CALLER_REPOSITORY": caller, "WORKFLOW_JOB_JSON": job, "PR_NUMBER": "42", "GH_API_RETRY_HELPERS": str(_stub_gh_api_retry(tmp_path))}
	env["GH_RETRY_MAX_ATTEMPTS"] = step_env["GH_RETRY_MAX_ATTEMPTS"]
	env.update(env_extra)
	return _run_script(script, tmp_path, env)


def test_activation_support_main_read_retried_then_resolves(tmp_path: Path) -> None:
	result, _values, outputs, calls = _run_activation_support(tmp_path, _ref("issue_pr_status.yml", "refs/heads/main"), MOCK_MAIN_FAIL_TIMES="1")
	assert result.returncode == 0, result.stderr
	assert outputs == {"support_sha": MAIN_TIP}
	assert len([call for call in calls if "branches/main" in call]) == 2
	assert "unverified" not in result.stdout
	# Issue #12271: three transient failures use up the first call's two
	# attempts; the step re-runs the read once and it resolves.
	result, _values, outputs, calls = _run_activation_support(tmp_path, _ref("issue_pr_status.yml", "refs/heads/main"), MOCK_MAIN_FAIL_TIMES="3")
	assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
	assert len([call for call in calls if "branches/main" in call]) == 4


def test_activation_support_main_read_failure_sets_unverified_reason(tmp_path: Path) -> None:
	main_ref = _ref("issue_pr_status.yml", "refs/heads/main")
	result, _values, outputs, calls = _run_activation_support(tmp_path, main_ref, MOCK_MAIN_FAIL_TIMES="99")
	assert result.returncode == 1
	assert outputs == {"unverified_reason": "main_read_failed"}
	# Two attempts per gh_api_retry call, and a transient give-up (rc 1) is
	# re-run once (issue #12271): four main reads in all.
	assert len([call for call in calls if "branches/main" in call]) == 4
	assert "::error::Activation support main branch is not confirmed protected." in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=unverified reason=main_read_failed" in result.stdout
	result, _values, outputs, _calls = _run_activation_support(tmp_path, main_ref, MOCK_MAIN_JSON=json.dumps({"protected": False, "commit": {"sha": MAIN_TIP}}))
	assert result.returncode == 1 and outputs == {"unverified_reason": "main_unprotected"}
	assert "::error::Activation support main branch is not confirmed protected." in result.stdout
	# Without the bootstrapped helper the step still runs: plain gh api, one read.
	result, _values, outputs, calls = _run_activation_support(tmp_path, main_ref, MOCK_MAIN_FAIL_TIMES="99", GH_API_RETRY_HELPERS="")
	assert result.returncode == 1 and outputs == {"unverified_reason": "main_read_failed"}
	assert len(calls) == 1
	# A consumer on stable whose tag read fails gets its own token.
	result, _values, outputs, _calls = _run_activation_support(
		tmp_path, _ref("issue_pr_status.yml", "refs/tags/stable"), caller="shubhodeep1/binance-blessings"
	)
	assert result.returncode == 1 and outputs == {"unverified_reason": "stable_tag_unavailable"}
	assert "::error::Activation support stable tag is unavailable." in result.stdout
	# An unapproved identity is not a read failure and writes no reason.
	result, _values, outputs, _calls = _run_activation_support(tmp_path, "evil/coding-workflows/.github/workflows/issue_pr_status.yml@refs/heads/main")
	assert result.returncode == 1 and outputs == {}


def test_activation_verify_job_records_unverified_on_resolve_failure() -> None:
	steps = yaml.safe_load((ROOT / ".github" / "workflows" / "issue_pr_status.yml").read_text(encoding="utf-8"))["jobs"]["activation-verify"]["steps"]
	names = [step.get("name") for step in steps]
	boot = names.index("Bootstrap GitHub API retry helper")
	resolve = names.index("Resolve trusted activation support commit")
	record = names.index("Record unverified activation")
	checkout = names.index("Checkout trusted activation support")
	assert boot < resolve < record < checkout
	boot_step = steps[boot]
	assert boot_step["continue-on-error"] is True
	assert "ACTIVATION_SUPPORT_BOOTSTRAP_DIR=${ghr_dir}/src" in boot_step["run"]
	assert "GH_API_RETRY_HELPERS=${ghr_dir}/gh_helpers.sh" in boot_step["run"]
	resolve_run = steps[resolve]["run"]
	assert 'source "${GH_API_RETRY_HELPERS:-/dev/null}" 2>/dev/null || true' in resolve_run
	assert "gh_api_retry repos/shubhodeep1/coding-workflows/branches/main" in resolve_run
	assert "gh api repos/" not in resolve_run and 'gh api "repos/' not in resolve_run
	assert steps[resolve]["env"]["PR_NUMBER"] == "${{ github.event.pull_request.number }}"
	record_step = steps[record]
	assert record_step["if"] == "failure() && steps.resolve_support.outputs.unverified_reason != ''"
	assert record_step["continue-on-error"] is True
	assert record_step["timeout-minutes"] == 15
	assert record_step["env"]["GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"] == "600"
	assert record_step["env"]["ACTIVATION_UNVERIFIED_REASON"] == "${{ steps.resolve_support.outputs.unverified_reason }}"
	assert record_step["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	record_run = record_step["run"]
	assert "${{" not in record_run
	assert "grep -q '^activation_record_unverified()'" in record_run
	assert '/scripts/activation_verify.sh" unverified' in record_run
	assert "reason=support_unavailable" in record_run and "reason=support_too_old" in record_run
	assert "@github.com" not in record_run and "x-access-token:%s" in record_run
	subprocess.run(["bash", "-n"], input=record_run, text=True, check=True)
	subprocess.run(["bash", "-n"], input=boot_step["run"], text=True, check=True)


def test_activation_unverified_record_step_skips_without_bootstrap(tmp_path: Path) -> None:
	record_run = _step("issue_pr_status.yml", "Record unverified activation")["run"]
	env = dict(os.environ, PR_NUMBER="42", ACTIVATION_UNVERIFIED_REASON="main_read_failed", GH_TOKEN="t", ACTIVATION_SUPPORT_BOOTSTRAP_DIR=str(tmp_path / "missing"))
	result = subprocess.run(["bash", "-c", record_run], cwd=tmp_path, env=env, capture_output=True, text=True)
	assert result.returncode == 0, result.stderr
	assert "ACTIVATION_VERIFY mode=unverified item=42 outcome=skip reason=support_unavailable" in result.stdout
	# Every skip branch sends the WARNING inline (no Telegram secret here, so
	# nothing is sent); retries in the resolve step are bounded.
	assert record_run.count("unv_inline_alert \"") == 3
	assert "api.telegram.org" in record_run and "X-Alert-Level: WARNING" in record_run
	resolve_env = _step("issue_pr_status.yml", "Resolve trusted activation support commit")["env"]
	assert resolve_env["GH_RETRY_MAX_ATTEMPTS"] == "2" and resolve_env["GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"] == "900"


# Issue #12271: the resolve step's reads share one 900 s rate-limit budget,
# and a rate-limited (75) GH_PAT read of main is repeated once with the job
# token in this repository only. The stub gh_api_retry "waits" by moving a
# fake clock (read by a fake `date`), so nothing really sleeps. Per call it
# logs "<pat|job> <cap> <endpoint>"; STUB_WAIT_<who>_<kind> is the reset
# distance (75 when it exceeds the cap), STUB_RC_/STUB_OUT_ the answer.
def _stub_budget_gh_api_retry(tmp_path: Path) -> Path:
	helper = tmp_path / "stub_budget_helpers.sh"
	helper.write_text(
		"gh_api_retry() {\n"
		"  local stub_endpoint=\"$1\" stub_who=pat stub_kind=other stub_wait stub_rc stub_out\n"
		"  [ \"${GH_TOKEN:-}\" != job-token ] || stub_who=job\n"
		"  case \"${stub_endpoint}\" in *branches/promote-candidate) stub_kind=pc ;; *branches/main) stub_kind=main ;; esac\n"
		"  printf '%s %s %s\\n' \"${stub_who}\" \"${GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS:-unset}\" \"${stub_endpoint}\" >> \"${STUB_RETRY_LOG}\"\n"
		"  stub_wait=\"STUB_WAIT_${stub_who}_${stub_kind}\"; stub_wait=\"${!stub_wait:-0}\"\n"
		"  stub_rc=\"STUB_RC_${stub_who}_${stub_kind}\"; stub_rc=\"${!stub_rc:-0}\"\n"
		"  stub_out=\"STUB_OUT_${stub_who}_${stub_kind}\"; stub_out=\"${!stub_out:-}\"\n"
		"  if [ \"${stub_wait}\" -gt 0 ]; then\n"
		"    [ \"${stub_wait}\" -le \"${GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS:-0}\" ] || return 75\n"
		"    echo $(( $(cat \"${STUB_CLOCK}\") + stub_wait )) > \"${STUB_CLOCK}\"\n"
		"  fi\n"
		"  [ \"${stub_rc}\" = 0 ] || return \"${stub_rc}\"\n"
		"  printf '%s\\n' \"${stub_out}\"\n"
		"}\n",
		encoding="utf-8",
	)
	return helper


CLOCK_START = 1_800_000_000


def _run_activation_budget(tmp_path: Path, workflow_ref: str, caller: str = SUPPORT_REPO, **env_extra: str):
	tmp_path.mkdir(parents=True, exist_ok=True)
	script = _step("issue_pr_status.yml", "Resolve trusted activation support commit")["run"]
	date_bin = tmp_path / "fake-date-bin"
	date_bin.mkdir(exist_ok=True)
	(date_bin / "date").write_text('#!/bin/sh\ncat "${STUB_CLOCK}"\n', encoding="utf-8")
	(date_bin / "date").chmod(0o755)
	clock = tmp_path / "clock"
	clock.write_text(f"{CLOCK_START}\n", encoding="utf-8")
	retry_log = tmp_path / "retry.log"
	retry_log.write_text("", encoding="utf-8")
	env = {
		"PATH": f"{date_bin}:{_fake_gh(tmp_path)}:{os.environ['PATH']}",
		"CALLER_REPOSITORY": caller,
		"WORKFLOW_JOB_JSON": json.dumps({"workflow_repository": SUPPORT_REPO, "workflow_ref": workflow_ref}),
		"PR_NUMBER": "42",
		"GH_API_RETRY_HELPERS": str(_stub_budget_gh_api_retry(tmp_path)),
		"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": _step("issue_pr_status.yml", "Resolve trusted activation support commit")["env"]["GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"],
		"AI_COMMENT_JOB_TOKEN": "job-token",
		"STUB_CLOCK": str(clock),
		"STUB_RETRY_LOG": str(retry_log),
		"STUB_OUT_pat_main": MAIN_PROTECTED,
		"STUB_OUT_job_main": MAIN_PROTECTED,
	}
	env.update(env_extra)
	result, _values, outputs, gh_calls = _run_script(script, tmp_path, env)
	reads = [line.split(" ", 2) for line in retry_log.read_text(encoding="utf-8").splitlines() if line]
	elapsed = int(clock.read_text(encoding="utf-8").strip()) - CLOCK_START
	return result, outputs, reads, elapsed, gh_calls


def test_activation_support_main_read_waits_within_shared_budget(tmp_path: Path) -> None:
	main_ref = _ref("issue_pr_status.yml", "refs/heads/main")
	pc_ref = _ref("issue_pr_status.yml", "refs/heads/promote-candidate")
	main_endpoint = "repos/shubhodeep1/coding-workflows/branches/main"
	# The incident: the reset was 293 s away; the read waits and resolves.
	result, outputs, reads, elapsed, gh_calls = _run_activation_budget(tmp_path / "a", main_ref, STUB_WAIT_pat_main="293")
	assert result.returncode == 0, result.stderr
	assert outputs == {"support_sha": MAIN_TIP}
	assert reads == [["pat", "900", main_endpoint]] and elapsed == 293 and gh_calls == []
	assert "source=main_job_token" not in result.stdout
	# The wait is taken off the verifier's model timeout: 1500 - 293 * 3 / 4.
	assert "ACTIVATION_VERIFY_TIMEOUT_SECS=1281" in (tmp_path / "a" / "github_env").read_text(encoding="utf-8")
	assert "SUPPORT_REF op=verify_budget spent_secs=293 timeout_secs=1281" in result.stdout
	# The budget is shared: after the promote-candidate read used 600 s the
	# main read gets the 300 s left, which still covers a 293 s reset.
	result, outputs, reads, elapsed, _gh = _run_activation_budget(
		tmp_path / "b", pc_ref, STUB_WAIT_pat_pc="600", STUB_OUT_pat_pc=PC_UNPROTECTED, STUB_WAIT_pat_main="293"
	)
	assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
	assert [(who, int(cap)) for who, cap, _endpoint in reads] == [("pat", 900), ("pat", 300)]
	assert elapsed == 893 and "SUPPORT_REF source=promote_candidate_unprotected" in result.stdout
	assert "ACTIVATION_VERIFY_TIMEOUT_SECS=831" in (tmp_path / "b" / "github_env").read_text(encoding="utf-8")
	# Two long waits cannot pass 900 s: the second read gives up (75) and,
	# without a job token, the step fails closed as before.
	result, outputs, reads, elapsed, _gh = _run_activation_budget(
		tmp_path / "c", pc_ref, STUB_WAIT_pat_pc="600", STUB_OUT_pat_pc=PC_UNPROTECTED, STUB_WAIT_pat_main="400", AI_COMMENT_JOB_TOKEN=""
	)
	assert result.returncode == 1 and outputs == {"unverified_reason": "main_read_failed"}
	assert [int(cap) for _who, cap, _endpoint in reads] == [900, 300] and elapsed == 600
	assert "ACTIVATION_VERIFY_TIMEOUT_SECS" not in (tmp_path / "c" / "github_env").read_text(encoding="utf-8")
	assert "::error::Activation support main branch is not confirmed protected." in result.stdout
	# The job-token read gets only what is left as well.
	result, outputs, reads, elapsed, _gh = _run_activation_budget(
		tmp_path / "d", main_ref, STUB_WAIT_pat_main="899", STUB_RC_pat_main="75"
	)
	assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
	assert [(who, int(cap)) for who, cap, _endpoint in reads] == [("pat", 900), ("job", 1)] and elapsed == 899
	assert sum(int(cap) for _who, cap, _endpoint in reads) <= 901


def test_activation_support_job_token_read_only_after_rate_limit(tmp_path: Path) -> None:
	main_ref = _ref("issue_pr_status.yml", "refs/heads/main")
	# Rate limited (75): the job token reads main once and the step resolves.
	result, outputs, reads, _elapsed, _gh = _run_activation_budget(tmp_path / "a", main_ref, STUB_RC_pat_main="75")
	assert result.returncode == 0 and outputs == {"support_sha": MAIN_TIP}, result.stderr
	assert [who for who, _cap, _endpoint in reads] == ["pat", "job"]
	assert result.stdout.count("SUPPORT_REF source=main_job_token") == 1
	assert "job-token" not in result.stdout + result.stderr
	# No wait: the verifier's model timeout is left alone.
	assert "ACTIVATION_VERIFY_TIMEOUT_SECS" not in (tmp_path / "a" / "github_env").read_text(encoding="utf-8")
	# The job token can read this repository: the caller grants contents: read.
	caller = yaml.safe_load((ROOT / ".github" / "workflows" / "internal-issue-pr-status.yml").read_text(encoding="utf-8"))
	assert caller["jobs"]["sync-status"]["permissions"].get("contents") == "read"
	# A transient or permanent failure is not an allowance problem; a
	# transient give-up (1) is re-run once with GH_PAT, a permanent one (2) not.
	for rc, expected_reads in (("1", ["pat", "pat"]), ("2", ["pat"])):
		result, outputs, reads, _elapsed, _gh = _run_activation_budget(tmp_path / f"rc{rc}", main_ref, STUB_RC_pat_main=rc)
		assert result.returncode == 1 and outputs == {"unverified_reason": "main_read_failed"}
		assert [who for who, _cap, _endpoint in reads] == expected_reads and "main_job_token" not in result.stdout
	# No job token in the environment: no second read.
	result, outputs, reads, _elapsed, _gh = _run_activation_budget(tmp_path / "e", main_ref, STUB_RC_pat_main="75", AI_COMMENT_JOB_TOKEN="")
	assert result.returncode == 1 and outputs == {"unverified_reason": "main_read_failed"} and len(reads) == 1
	# The job-token answer passes the same protection check.
	result, outputs, reads, _elapsed, _gh = _run_activation_budget(
		tmp_path / "u", main_ref, STUB_RC_pat_main="75", STUB_OUT_job_main=json.dumps({"protected": False, "commit": {"sha": MAIN_TIP}})
	)
	assert result.returncode == 1 and outputs == {"unverified_reason": "main_unprotected"}
	assert "::error::Activation support main branch is not confirmed protected." in result.stdout
	# A failed job-token read keeps main_read_failed.
	for rc, expected_reads in (("75", ["pat", "job"]), ("1", ["pat", "job", "job"])):
		result, outputs, reads, _elapsed, _gh = _run_activation_budget(tmp_path / f"j{rc}", main_ref, STUB_RC_pat_main="75", STUB_RC_job_main=rc)
		assert result.returncode == 1 and outputs == {"unverified_reason": "main_read_failed"}
		assert [who for who, _cap, _endpoint in reads] == expected_reads
		# The source line is logged only after a job-token read that answered.
		assert "source=main_job_token" not in result.stdout
	# Consumers never use the job token, even when rate limited.
	result, outputs, reads, _elapsed, _gh = _run_activation_budget(
		tmp_path / "c", _ref("issue_pr_status.yml", "refs/tags/stable"), caller="shubhodeep1/binance-blessings", STUB_RC_pat_other="75"
	)
	assert result.returncode == 1 and outputs == {"unverified_reason": "stable_tag_unavailable"}
	assert [who for who, _cap, _endpoint in reads] == ["pat"] and "main_job_token" not in result.stdout


def _script_prefix(script: str, stop_marker: str, tail: str) -> str:
	index = script.index(stop_marker)
	return script[:index] + tail


def test_validate_support_sites_take_protected_promote_candidate_tip(tmp_path: Path) -> None:
	# The gh-retry bootstrap stays byte-identical across workflows
	# (tests/test_workflow_gh_retry_fallback_contract.py), so only the resolver
	# and the support-files fetch follow promote-candidate.
	exact = _ref("validate.yml", "refs/heads/promote-candidate")
	resolver = _substitute(_step("validate.yml", "Resolve integration ref")["run"], SUPPORT_REPO)
	resolver = _script_prefix(resolver, "resolver_stage_root=", 'echo "RESOLVER=${resolver_ref}|${resolver_ref_pinned}" >> "$GITHUB_ENV"\n')
	support = _step("validate.yml", "Fetch workflow support files")["run"]
	support = _script_prefix(support, "helper_stage_root=", "")
	cases = (
		(exact, PC_PROTECTED, f"{PC_TIP}|true", PC_TIP),
		(exact, PC_UNPROTECTED, f"{GITHUB_SHA}|false", "main"),
		(_ref("validate.yml", "refs/heads/promote-candidate-x"), PC_PROTECTED, f"{GITHUB_SHA}|false", "main"),
		(_ref("plan.yml", "refs/heads/promote-candidate"), PC_PROTECTED, f"{GITHUB_SHA}|false", "main"),
		(_ref("validate.yml", "refs/heads/main"), PC_PROTECTED, f"{GITHUB_SHA}|false", "main"),
	)
	for workflow_ref, pc_json, resolver_expected, helper_ref in cases:
		job = json.dumps({"workflow_ref": workflow_ref})
		env = {"GITHUB_REPOSITORY": SUPPORT_REPO, "SUPPORT_REF_WORKFLOW_JOB_JSON": job, "VALIDATE_WORKFLOW_JOB_JSON": job, "TRACKING_ISSUE": "5"}
		result, values, outputs, _calls = _run_script(resolver, tmp_path, env, pc_json=pc_json)
		assert result.returncode == 0 and values == {"RESOLVER": resolver_expected}, (workflow_ref, result.stderr)
		expected_outputs = {"promote_candidate_checked": "true"} if workflow_ref == exact else {}
		if helper_ref == PC_TIP:
			expected_outputs["promote_candidate_sha"] = PC_TIP
		assert outputs == expected_outputs, (workflow_ref, outputs)
		result, _values, _outputs, _calls = _run_script(support, tmp_path, env, pc_json=pc_json)
		assert result.returncode == 0, (workflow_ref, result.stderr)
		assert f"VALIDATE_SUPPORT_REF ref={helper_ref} " in result.stdout, (workflow_ref, result.stdout)
	# Both checkouts use one candidate commit: the support fetch reuses the
	# resolver's accepted SHA instead of reading the (possibly moved) branch.
	moved = "c" * 40
	job = json.dumps({"workflow_ref": exact})
	env = {"GITHUB_REPOSITORY": SUPPORT_REPO, "VALIDATE_WORKFLOW_JOB_JSON": job, "VALIDATE_PROMOTE_CANDIDATE_SHA": moved}
	result, _values, _outputs, calls = _run_script(support, tmp_path, env)
	assert result.returncode == 0 and calls == [], result.stderr
	assert f"VALIDATE_SUPPORT_REF ref={moved} " in result.stdout, result.stdout
	# The reused output only applies on the exact promote-candidate ref.
	job = json.dumps({"workflow_ref": _ref("validate.yml", "refs/heads/main")})
	env["VALIDATE_WORKFLOW_JOB_JSON"] = job
	result, _values, _outputs, calls = _run_script(support, tmp_path, env)
	assert result.returncode == 0 and calls == [], result.stderr
	assert "VALIDATE_SUPPORT_REF ref=main " in result.stdout, result.stdout
	# When the resolver read the branch and rejected it, the support fetch keeps
	# main instead of reading again (a second read could pick a different source).
	env = {
		"GITHUB_REPOSITORY": SUPPORT_REPO,
		"VALIDATE_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": exact}),
		"VALIDATE_PROMOTE_CANDIDATE_SHA": "",
		"VALIDATE_PROMOTE_CANDIDATE_CHECKED": "true",
	}
	result, _values, _outputs, calls = _run_script(support, tmp_path, env, pc_json=PC_PROTECTED)
	assert result.returncode == 0 and calls == [], result.stderr
	assert "VALIDATE_SUPPORT_REF ref=main " in result.stdout, result.stdout
	assert "SUPPORT_REF source=promote_candidate_unprotected" in result.stdout, result.stdout


def test_memory_maintenance_checks_out_protected_promote_candidate_tip(tmp_path: Path) -> None:
	step = _step("memory_maintenance.yml", "Resolve workflow support ref")
	assert step["id"] == "promote_candidate_ref"
	checkout = _step("memory_maintenance.yml", "Checkout repository")
	assert checkout["with"]["ref"] == "${{ steps.promote_candidate_ref.outputs.ref }}"
	exact = _ref("memory_maintenance.yml", "refs/heads/promote-candidate")
	# The step also writes workflow_src_ref (the trusted .codex-workflow-src
	# ref, Refs #10483): this repository's run tree, a consumer's pinned
	# 40-hex SHA, else stable.
	consumer_pin = "b" * 40
	cases = (
		(SUPPORT_REPO, exact, PC_PROTECTED, {"ref": PC_TIP, "workflow_src_ref": PC_TIP}),
		(SUPPORT_REPO, exact, PC_UNPROTECTED, {"workflow_src_ref": GITHUB_SHA}),
		(SUPPORT_REPO, _ref("memory_maintenance.yml", "refs/heads/promote-candidate-x"), PC_PROTECTED, {"workflow_src_ref": GITHUB_SHA}),
		(SUPPORT_REPO, _ref("memory_maintenance.yml", "refs/heads/main"), PC_PROTECTED, {"workflow_src_ref": GITHUB_SHA}),
		("shubhodeep1/binance-blessings", exact, PC_PROTECTED, {"workflow_src_ref": "stable"}),
		("shubhodeep1/binance-blessings", _ref("memory_maintenance.yml", consumer_pin), PC_PROTECTED, {"workflow_src_ref": consumer_pin}),
	)
	for caller, workflow_ref, pc_json, expected in cases:
		env = {
			"CALLER_REPOSITORY": caller,
			"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": workflow_ref}),
			"GITHUB_SHA": GITHUB_SHA,
		}
		result, _values, outputs, _calls = _run_script(step["run"], tmp_path, env, pc_json=pc_json)
		assert result.returncode == 0 and outputs == expected, (caller, workflow_ref, result.stderr)


@pytest.mark.parametrize("workflow", ALL_PROMOTE_CANDIDATE_WORKFLOWS)
def test_promote_candidate_markers_present(workflow: str) -> None:
	text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
	assert "SUPPORT_REF source=promote_candidate sha=" in text, workflow
	assert "SUPPORT_REF source=promote_candidate_unprotected" in text, workflow
	assert f"{workflow.replace('.yml', '')}\\.yml@refs/heads/promote-candidate$" in text, workflow


# validate.yml's heal-report job (docs/plans/validation-failure-harness-routing-plan.md,
# Phase 1) resolves and checks its support ref like implement.yml's. validate.yml
# is not in WORKFLOWS: its validate job has no main fallback checkout or
# "Ensure workflow support source checkout" step, so it is checked here.


def _validate_heal_report_job() -> dict:
	data = yaml.safe_load((ROOT / ".github" / "workflows" / "validate.yml").read_text(encoding="utf-8"))
	return data["jobs"]["heal-report"]


def test_validate_heal_report_job_shape() -> None:
	job = _validate_heal_report_job()
	assert job["needs"] == "validate"
	assert job["permissions"] == {"id-token": "write"}
	assert job["timeout-minutes"] == 10
	assert job["env"]["WORKFLOW_HEAL_PHASE"] == "validate"
	condition = job["if"]
	assert "needs.validate.result == 'failure'" in condition
	assert "needs.validate.outputs.harness_report == 'true'" in condition
	assert "vars.WORKFLOW_HEAL_ENABLED" in condition and "vars.VALIDATION_HARNESS_HEAL_ENABLED" in condition


def test_validate_heal_report_support_ref_follows_the_pin(tmp_path: Path) -> None:
	steps = [step for step in _validate_heal_report_job()["steps"] if step.get("name") == "Resolve workflow support ref"]
	assert len(steps) == 1
	step = steps[0]
	assert step["env"]["SUPPORT_REF_WORKFLOW_JOB_JSON"] == "${{ toJSON(job) }}"
	reusable = f"{SUPPORT_REPO}/.github/workflows/validate.yml"
	cases = (
		("shubhodeep1/binance-blessings", f"{reusable}@{PIN}", PIN),
		("shubhodeep1/binance-blessings", f"{reusable}@refs/tags/stable", "stable"),
		("shubhodeep1/binance-blessings", f"{reusable}@refs/heads/main", "stable"),
		("shubhodeep1/binance-blessings", "", "stable"),
		("shubhodeep1/binance-blessings", f"{SUPPORT_REPO}/.github/workflows/implement.yml@{PIN}", "stable"),
		("shubhodeep1/binance-blessings", f"evil/coding-workflows/.github/workflows/validate.yml@{PIN}", "stable"),
		("shubhodeep1/binance-blessings", f"{reusable}@{PIN[:-1]}", "stable"),
		(SUPPORT_REPO, f"{reusable}@{PIN}", "1" * 40),
		(SUPPORT_REPO, f"{reusable}@refs/heads/main", "1" * 40),
	)
	assert step["env"]["SUPPORT_REF_REPOSITORY"] == "${{ github.repository }}"
	assert step["env"]["SUPPORT_REF_HEAD_SHA"] == "${{ github.sha }}"
	assert "${{" not in step["run"]
	for repository, workflow_ref, expected in cases:
		result, values, _outputs, _calls = _run_script(
			step["run"],
			tmp_path,
			{
				"SUPPORT_REF_REPOSITORY": repository,
				"SUPPORT_REF_HEAD_SHA": GITHUB_SHA,
				"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": workflow_ref}),
			},
		)
		assert result.returncode == 0, result.stderr
		assert values == {"SCRIPT_REF": expected}, (repository, workflow_ref, values)
	result, values, _outputs, calls = _run_script(
		step["run"],
		tmp_path,
		{
			"SUPPORT_REF_REPOSITORY": SUPPORT_REPO,
			"SUPPORT_REF_HEAD_SHA": GITHUB_SHA,
			"SUPPORT_REF_WORKFLOW_JOB_JSON": json.dumps({"workflow_ref": _ref("validate.yml", "refs/heads/promote-candidate")}),
		},
	)
	assert result.returncode == 0, result.stderr
	assert values == {"SCRIPT_REF": PC_TIP} and len(calls) == 1
	assert f"SUPPORT_REF source=promote_candidate sha={PC_TIP}" in result.stdout


def test_validate_heal_report_support_checkout_is_verified_before_use() -> None:
	steps = _validate_heal_report_job()["steps"]
	index = next(
		i
		for i, step in enumerate(steps)
		if str(step.get("uses", "")).startswith("actions/checkout@")
		and (step.get("with") or {}).get("repository") == SUPPORT_REPO
		and (step.get("with") or {}).get("path") == ".codex-workflow-src"
	)
	checkout = steps[index]["with"]
	assert checkout["ref"] == "${{ env.SCRIPT_REF }}"
	assert checkout["persist-credentials"] is False and checkout["sparse-checkout"] == "scripts"
	user = next(later for later in steps[index + 1 :] if ".codex-workflow-src" in str(later.get("run", "")))
	script = str(user["run"])
	assert "${{" not in script
	assert '=~ ^[0-9a-f]{40}$ ]]' in script and "git -C .codex-workflow-src rev-parse HEAD" in script and '"${SCRIPT_REF' in script


# SEC-001 (Refs #12695): a GH_PAT support checkout must not leave the token in
# the checkout's .git/config, where later agent or PR-derived steps can read
# it. Nothing runs network git in these directories (only a local rev-parse),
# so no step needs the persisted credential.
_NO_PERSIST_SUPPORT_CHECKOUT_COUNTS = {"clarify.yml": 4, "plan.yml": 4, "implement.yml": 8}


@pytest.mark.parametrize("workflow", sorted(_NO_PERSIST_SUPPORT_CHECKOUT_COUNTS))
def test_support_checkouts_do_not_persist_credentials(workflow: str) -> None:
	data = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	matched = 0
	for job_name, job in data["jobs"].items():
		for step in job.get("steps", []):
			with_ = step.get("with") or {}
			if not str(step.get("uses", "")).startswith("actions/checkout@") or with_.get("repository") != SUPPORT_REPO:
				continue
			if with_.get("path") not in (".codex-workflow-src", ".codex-workflow-src-main"):
				continue
			if "secrets.GH_PAT" not in str(with_.get("token", "")):
				continue
			assert with_.get("persist-credentials") is False, (workflow, job_name, step.get("name"))
			assert "filter" not in with_, (workflow, job_name, step.get("name"))
			matched += 1
	assert matched == _NO_PERSIST_SUPPORT_CHECKOUT_COUNTS[workflow], (workflow, matched)


# SEC-001 batch d (Refs #12729): the `.codex-workflow-src` GH_PAT support
# checkouts of orchestrate_poll.yml and review_autofix.yml, and the
# orchestrate_poll `.codex-workflow-src-main` snapshots (only read locally,
# then removed), do not persist the token either.
_NO_PERSIST_CODEX_SRC_CHECKOUT_COUNTS = {"orchestrate_poll.yml": 7, "review_autofix.yml": 6}


@pytest.mark.parametrize("workflow", sorted(_NO_PERSIST_CODEX_SRC_CHECKOUT_COUNTS))
def test_codex_src_support_checkouts_do_not_persist_credentials(workflow: str) -> None:
	data = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
	matched = 0
	for job_name, job in data["jobs"].items():
		for step in job.get("steps", []):
			with_ = step.get("with") or {}
			if not str(step.get("uses", "")).startswith("actions/checkout@") or with_.get("repository") != SUPPORT_REPO:
				continue
			if with_.get("path") not in (".codex-workflow-src", ".codex-workflow-src-main"):
				continue
			if "secrets.GH_PAT" not in str(with_.get("token", "")):
				continue
			assert with_.get("persist-credentials") is False, (workflow, job_name, step.get("name"))
			assert "filter" not in with_, (workflow, job_name, step.get("name"))
			matched += 1
	assert matched == _NO_PERSIST_CODEX_SRC_CHECKOUT_COUNTS[workflow], (workflow, matched)
