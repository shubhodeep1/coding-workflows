"""Consumer managed-wrapper integrity check (workflow_integrity.yml).

Structural tests pin the wiring (template, profiles, status context, the
verifier copy); behavioural tests run the inline checker against throwaway
git repositories.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from workflow_wrapper_refs import pin_reusable_workflow_refs  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "workflow_integrity.yml"
UPDATE_WORKFLOWS = REPO_ROOT / ".github" / "workflows" / "update_workflows.yml"
TEMPLATE = REPO_ROOT / "workflow-templates" / "ai-workflow-integrity.yml"
PROFILES = REPO_ROOT / "workflow-templates" / "profiles"
RELEASE_SHA = "a" * 40
OTHER_SHA = "b" * 40


def _heredoc(text: str, tag: str) -> str:
	body = text.split(f"<<'{tag}'\n", 1)[1].split(f"\n          {tag}\n", 1)[0]
	return "\n".join(line[10:] if line.strip() else "" for line in body.split("\n")) + "\n"


@pytest.fixture()
def checker(tmp_path: Path) -> Path:
	path = tmp_path / "workflow_integrity.py"
	path.write_text(_heredoc(WORKFLOW.read_text(encoding="utf-8"), "WORKFLOW_INTEGRITY_PY"), encoding="utf-8")
	return path


def _run(checker: Path, *args: str) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, "-I", str(checker), *args],
		capture_output=True,
		text=True,
		env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
	)


def _render(name: str, sha: str = RELEASE_SHA) -> str:
	return pin_reusable_workflow_refs((REPO_ROOT / "workflow-templates" / name).read_text(encoding="utf-8"), sha)


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict, message: str) -> str:
	workflows = repo / ".github" / "workflows"
	workflows.mkdir(parents=True, exist_ok=True)
	for name, content in files.items():
		target = workflows / name
		if content is None:
			target.unlink()
		else:
			target.write_text(content, encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", message)
	return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def consumer(tmp_path: Path) -> Path:
	repo = tmp_path / "consumer"
	repo.mkdir()
	_git(repo, "init", "-q")
	return repo


def _profile(tmp_path: Path, names: list) -> Path:
	path = tmp_path / "profile.txt"
	path.write_text("\n".join(names) + "\n", encoding="utf-8")
	return path


def _rendered_dir(tmp_path: Path, sha: str = RELEASE_SHA) -> Path:
	out = tmp_path / f"rendered-{sha[:4]}"
	out.mkdir()
	for template in (REPO_ROOT / "workflow-templates").glob("*.yml"):
		(out / template.name).write_text(_render(template.name, sha), encoding="utf-8")
	return out


def _extract(checker: Path, repo: Path, sha: str, dest: Path) -> Path:
	result = _run(checker, "extract", str(repo), sha, str(dest))
	assert result.returncode == 0, result.stdout + result.stderr
	return dest


PRISTINE = ("ai-clarify.yml", "ai-plan.yml", "ai-update-workflows.yml", "ai-workflow-integrity.yml")


def _pristine(sha: str = RELEASE_SHA) -> dict:
	return {name: _render(name, sha) for name in PRISTINE}


# ── Structural contract ──────────────────────────────────────────────────


def test_template_runs_from_base_branch_and_forwards_only_gh_pat() -> None:
	template = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
	triggers = template[True]
	assert set(triggers) == {"pull_request_target", "push"}
	assert triggers["push"]["branches"] == ["**"]
	# A push starts a run only when it changes a workflow file; the
	# pull_request_target run posts the required status and is never filtered.
	assert triggers["push"]["paths"] == [".github/workflows/**"]
	assert set(triggers["push"]) == {"branches", "paths"}
	assert triggers["pull_request_target"] == {"types": ["opened", "synchronize", "reopened"]}
	assert template["permissions"] == {"contents": "read", "statuses": "write"}
	job = template["jobs"]["integrity"]
	assert job["uses"] == "shubhodeep1/coding-workflows/.github/workflows/workflow_integrity.yml@stable"
	assert job["secrets"] == {"GH_PAT": "${{ secrets.GH_PAT }}"}
	assert "secrets: inherit" not in TEMPLATE.read_text(encoding="utf-8")
	# The renderer pins it like every other wrapper.
	assert f"workflow_integrity.yml@{RELEASE_SHA} # stable" in _render("ai-workflow-integrity.yml")


@pytest.mark.parametrize("profile", ["core", "standard", "full"])
def test_every_install_profile_ships_the_integrity_wrapper(profile: str) -> None:
	names = (PROFILES / f"{profile}.txt").read_text(encoding="utf-8").split()
	assert "ai-workflow-integrity.yml" in names


def test_signed_manifest_verifier_is_a_copy_of_the_sync_verifier() -> None:
	ours = _heredoc(WORKFLOW.read_text(encoding="utf-8"), "SYNC_VERIFY_PY")
	sync = _heredoc(UPDATE_WORKFLOWS.read_text(encoding="utf-8"), "SYNC_VERIFY_PY")
	assert ours == sync
	text = WORKFLOW.read_text(encoding="utf-8")
	assert "--cert-identity-regex '^https://github\\.com/shubhodeep1/coding-workflows/\\.github/workflows/(test-and-mark-stable|mark-stable)\\.yml@refs/heads/stable$'" in text
	assert "--deny-self-hosted-runners" in text


def test_reusable_workflow_wiring() -> None:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	assert set(workflow["on"]["workflow_call"]["secrets"]) == {"GH_PAT"}
	job = workflow["jobs"]["integrity"]
	assert job["env"]["INTEGRITY_STATUS_CONTEXT"] == "coding-workflows/workflow-integrity"
	steps = job["steps"]
	names = [step["name"] for step in steps]
	assert names.index("Verify signed sync manifest") < names.index("Compare managed wrappers with the pinned release")
	assert steps[-1]["name"] == "Publish integrity result"
	assert steps[-1]["if"] == "always()"
	for step in steps:
		# Event data reaches the shell only through env.
		assert "${{" not in step.get("run", ""), step["name"]
	compare = next(step for step in steps if step["name"].startswith("Compare managed"))
	assert compare["if"] == "steps.verify_manifest.outcome == 'success'"


FETCH_BEGIN = "          # BEGIN sync manifest fetch (byte-identical in update_workflows.yml and workflow_integrity.yml; tests pin it)\n"
FETCH_END = "          # END sync manifest fetch\n"


def _fetch_block(text: str) -> str:
	assert text.count(FETCH_BEGIN) == 1 and text.count(FETCH_END) == 1
	return text.split(FETCH_BEGIN, 1)[1].split(FETCH_END, 1)[0]


def test_manifest_fetch_block_is_a_copy_of_the_sync_fetch_block() -> None:
	# The rate-limit aware manifest fetch (#9937) is the same inline shell in
	# both workflows; neither may source upstream code before verification.
	ours = _fetch_block(WORKFLOW.read_text(encoding="utf-8"))
	sync = _fetch_block(UPDATE_WORKFLOWS.read_text(encoding="utf-8"))
	assert ours.strip()
	assert ours == sync
	assert "ERR_SYNC_MANIFEST_FETCH_FAILED" in ours
	assert "source " not in ours
	text = WORKFLOW.read_text(encoding="utf-8")
	verify = text[text.index("      - name: Verify signed sync manifest"):text.index("      - name: Compare managed wrappers")]
	assert FETCH_BEGIN in verify
	assert "gh release download" not in verify


def test_integrity_job_timeout_covers_rate_limit_wait() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	minutes = int(re.search(r"^    timeout-minutes: (\d+)$", text, re.M).group(1))
	assert 30 <= minutes <= 360


def test_push_runs_never_post_the_pull_request_status() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	publish = text[text.index("      - name: Publish integrity result"):]
	assert 'if [ "${MODE}" = "pull_request" ]' in publish
	resolve = text[text.index("      - name: Resolve integrity inputs"):text.index("      - name: Read consumer workflow trees")]
	assert 'if [ "${MODE}" = "pull_request" ]; then' in resolve


def test_push_path_filter_covers_every_managed_candidate(checker, consumer, tmp_path) -> None:
	"""The wrapper's push trigger is filtered to `.github/workflows/**`. That
	is safe only while the checker can never report a managed candidate
	outside that directory: a push to an existing branch that changes none of
	its files must be one the unfiltered run would have ended at
	`no_managed_wrapper_changed`. This test covers that same-branch case only.
	A push that creates a branch, or whose old tip is gone, is compared with
	the default branch, so the filter can skip a push run that would have
	reported a stale wrapper; the unfiltered pull_request_target run still
	judges that branch."""
	text = WORKFLOW.read_text(encoding="utf-8")
	# The checker lists one directory of the tree and keeps its top-level files.
	assert text.count('"ls-tree"') == 1
	assert 'git(repo, "ls-tree", "-z", "--full-tree", sha, "--", ".github/workflows/")' in text
	assert 'if path.decode("utf-8", "replace") != f".github/workflows/{name}" or not NAME_RE.match(name):' in text

	upstream_caller = "jobs:\n  x:\n    uses: shubhodeep1/coding-workflows/.github/workflows/review.yml@main\n"
	base = _commit(consumer, _pristine(), "base")
	# Upstream callers and wrapper-named files everywhere except the top
	# level of .github/workflows/: none of them is a candidate.
	for outside in (
		"ai-plan.yml",
		"ai-workflow-integrity.yml",
		".github/ai-update-workflows.yml",
		".github/workflows/nested/ai-plan.yml",
		"workflows/mine.yml",
	):
		target = consumer / outside
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(upstream_caller, encoding="utf-8")
	head = _commit(consumer, {}, "files outside the workflows directory")
	changed_paths = _git(consumer, "diff", "--name-only", base, head).splitlines()
	assert len(changed_paths) == 5
	assert not [p for p in changed_paths if p.startswith(".github/workflows/") and p.count("/") == 2]
	result = _run(checker, "detect", str(_extract(checker, consumer, base, tmp_path / "b")), str(_extract(checker, consumer, head, tmp_path / "h")))
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == ""

	# A managed wrapper change is always a path the filter matches.
	tampered = _commit(consumer, {"ai-plan.yml": _pristine()["ai-plan.yml"] + "# local tweak\n"}, "tamper")
	result = _run(checker, "detect", str(_extract(checker, consumer, head, tmp_path / "h2")), str(_extract(checker, consumer, tampered, tmp_path / "t")))
	assert result.stdout.strip() == "ai-plan.yml"
	assert _git(consumer, "diff", "--name-only", head, tampered).splitlines() == [".github/workflows/ai-plan.yml"]


# ── Behaviour of the inline checker ──────────────────────────────────────


def test_unchanged_managed_wrappers_are_skipped(checker, consumer, tmp_path) -> None:
	base = _commit(consumer, _pristine(), "base")
	head = _commit(consumer, {"ci.yml": "name: ci\non: push\n"}, "own workflow")
	result = _run(checker, "detect", str(_extract(checker, consumer, base, tmp_path / "b")), str(_extract(checker, consumer, head, tmp_path / "h")))
	assert result.returncode == 0
	assert result.stdout.strip() == ""


def test_detect_reports_edits_deletions_and_new_upstream_callers(checker, consumer, tmp_path) -> None:
	files = _pristine()
	base = _commit(consumer, files, "base")
	head = _commit(
		consumer,
		{
			"ai-plan.yml": files["ai-plan.yml"] + "# local tweak\n",
			"ai-clarify.yml": None,
			"mine.yml": "jobs:\n  x:\n    uses: shubhodeep1/coding-workflows/.github/workflows/review.yml@main\n",
		},
		"edits",
	)
	result = _run(checker, "detect", str(_extract(checker, consumer, base, tmp_path / "b")), str(_extract(checker, consumer, head, tmp_path / "h")))
	assert result.stdout.strip() == "ai-clarify.yml,ai-plan.yml,mine.yml"


def test_pin_reads_the_integrity_wrapper(checker, tmp_path) -> None:
	head = tmp_path / "h"
	head.mkdir()
	assert _run(checker, "pin", str(head)).stdout.strip() == "integrity_wrapper_missing"
	(head / "ai-workflow-integrity.yml").write_text(_render("ai-workflow-integrity.yml"), encoding="utf-8")
	ok = _run(checker, "pin", str(head))
	assert ok.returncode == 0 and ok.stdout.strip() == RELEASE_SHA
	(head / "ai-workflow-integrity.yml").write_text((REPO_ROOT / "workflow-templates/ai-workflow-integrity.yml").read_text(encoding="utf-8"), encoding="utf-8")
	assert _run(checker, "pin", str(head)).stdout.strip() == "pin_not_sha ref=stable"
	text = _render("ai-workflow-integrity.yml") + "  other:\n    uses: shubhodeep1/coding-workflows/.github/workflows/x.yml@" + OTHER_SHA + "\n"
	(head / "ai-workflow-integrity.yml").write_text(text, encoding="utf-8")
	assert _run(checker, "pin", str(head)).stdout.startswith("pin_ambiguous")


def test_compare_accepts_a_pristine_tree(checker, consumer, tmp_path) -> None:
	sha = _commit(consumer, _pristine(), "base")
	tree = _extract(checker, consumer, sha, tmp_path / "h")
	result = _run(checker, "compare", str(tree), str(tree), str(_rendered_dir(tmp_path)), str(_profile(tmp_path, ["ai-clarify.yml", "ai-plan.yml"])), RELEASE_SHA)
	assert result.returncode == 0, result.stdout
	assert result.stdout.strip().endswith("checked=4 problems=0")


def test_compare_rejects_edits_deletions_and_mixed_pins(checker, consumer, tmp_path) -> None:
	files = _pristine()
	base = _commit(consumer, files, "base")
	head = _commit(
		consumer,
		{
			"ai-plan.yml": files["ai-plan.yml"].replace("issues: write", "issues: write\n  pull-requests: write"),
			"ai-clarify.yml": _render("ai-clarify.yml", OTHER_SHA),
			"ai-update-workflows.yml": None,
		},
		"tamper",
	)
	result = _run(
		checker,
		"compare",
		str(_extract(checker, consumer, base, tmp_path / "b")),
		str(_extract(checker, consumer, head, tmp_path / "h")),
		str(_rendered_dir(tmp_path)),
		str(_profile(tmp_path, ["ai-clarify.yml", "ai-plan.yml"])),
		RELEASE_SHA,
	)
	assert result.returncode == 1
	lines = result.stdout.strip().splitlines()
	assert "modified file=ai-clarify.yml" in lines
	assert "modified file=ai-plan.yml" in lines
	assert "missing file=ai-update-workflows.yml" in lines


def test_compare_treats_a_never_installed_updater_as_unmanaged(checker, consumer, tmp_path) -> None:
	files = {name: content for name, content in _pristine().items() if name != "ai-update-workflows.yml"}
	sha = _commit(consumer, files, "base")
	tree = _extract(checker, consumer, sha, tmp_path / "h")
	profile = _profile(tmp_path, ["ai-clarify.yml", "ai-plan.yml", "ai-update-workflows.yml"])
	result = _run(checker, "compare", str(tree), str(tree), str(_rendered_dir(tmp_path)), str(profile), RELEASE_SHA)
	assert result.returncode == 0, result.stdout


def test_compare_requires_the_release_to_ship_every_managed_template(checker, consumer, tmp_path) -> None:
	sha = _commit(consumer, _pristine(), "base")
	tree = _extract(checker, consumer, sha, tmp_path / "h")
	rendered = _rendered_dir(tmp_path)
	(rendered / "ai-workflow-integrity.yml").unlink()
	result = _run(checker, "compare", str(tree), str(tree), str(rendered), str(_profile(tmp_path, ["ai-plan.yml"])), RELEASE_SHA)
	assert result.returncode == 1
	assert f"template_missing file=ai-workflow-integrity.yml release={RELEASE_SHA}" in result.stdout


def test_symlinked_wrapper_never_matches(checker, consumer, tmp_path) -> None:
	files = _pristine()
	base = _commit(consumer, files, "base")
	workflows = consumer / ".github" / "workflows"
	(workflows / "ai-plan.yml").unlink()
	(workflows / "real.txt").write_text(files["ai-plan.yml"], encoding="utf-8")
	os.symlink("real.txt", workflows / "ai-plan.yml")
	head = _commit(consumer, {}, "symlink")
	base_dir = _extract(checker, consumer, base, tmp_path / "b")
	head_dir = _extract(checker, consumer, head, tmp_path / "h")
	assert "ai-plan.yml" in _run(checker, "detect", str(base_dir), str(head_dir)).stdout
	result = _run(checker, "compare", str(base_dir), str(head_dir), str(_rendered_dir(tmp_path)), str(_profile(tmp_path, ["ai-plan.yml"])), RELEASE_SHA)
	assert "modified file=ai-plan.yml" in result.stdout


def test_extract_rejects_non_sha_input(checker, consumer, tmp_path) -> None:
	_commit(consumer, _pristine(), "base")
	result = _run(checker, "extract", str(consumer), "HEAD", str(tmp_path / "x"))
	assert result.returncode == 1
	assert result.stdout.strip() == "invalid_sha"
	assert re.fullmatch(r"[0-9a-f]{40}", _git(consumer, "rev-parse", "HEAD"))



# ── Pull request mode compares with the merge base (#10791) ──────────────


def _compare_payload(tmp_path: Path, name: str, payload: object) -> Path:
	path = tmp_path / name
	path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
	return path


def test_merge_base_subcommand_reads_compare_json(checker, tmp_path) -> None:
	good = _compare_payload(tmp_path, "good.json", {"merge_base_commit": {"sha": RELEASE_SHA}, "status": "behind"})
	result = _run(checker, "merge-base", str(good))
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout.strip() == RELEASE_SHA
	bad_payloads = [
		{},
		[],
		{"merge_base_commit": None},
		{"merge_base_commit": {}},
		{"merge_base_commit": {"sha": "A" * 40}},
		{"merge_base_commit": {"sha": "a" * 39}},
		{"merge_base_commit": {"sha": "g" * 40}},
		{"merge_base_commit": {"sha": RELEASE_SHA + "\n" + OTHER_SHA}},
		"not json",
	]
	for idx, payload in enumerate(bad_payloads):
		result = _run(checker, "merge-base", str(_compare_payload(tmp_path, f"bad{idx}.json", payload)))
		assert result.returncode == 1, payload
		assert result.stdout.strip() == "merge_base_invalid", payload
	assert _run(checker, "merge-base", str(tmp_path / "missing.json")).returncode == 1


def _branch_behind_wrapper_sync(consumer: Path) -> tuple[str, str]:
	"""Commit A (wrappers at an old release), then main syncs them (B)."""
	old = _commit(consumer, _pristine(OTHER_SHA), "wrappers at the old release")
	synced = _commit(consumer, _pristine(RELEASE_SHA), "wrapper sync")
	_git(consumer, "checkout", "-q", "--detach", old)
	return old, synced


def test_docs_only_pr_behind_wrapper_sync_passes_against_merge_base(checker, consumer, tmp_path) -> None:
	old, synced = _branch_behind_wrapper_sync(consumer)
	(consumer / "docs").mkdir()
	(consumer / "docs" / "plan.md").write_text("# plan\n", encoding="utf-8")
	head = _commit(consumer, {}, "docs only")
	assert _git(consumer, "merge-base", synced, head) == old
	compare_json = _compare_payload(tmp_path, "compare.json", {"merge_base_commit": {"sha": old}})
	merge_base = _run(checker, "merge-base", str(compare_json))
	assert merge_base.returncode == 0 and merge_base.stdout.strip() == old
	head_dir = _extract(checker, consumer, head, tmp_path / "h")
	against_merge_base = _run(checker, "detect", str(_extract(checker, consumer, old, tmp_path / "mb")), str(head_dir))
	assert against_merge_base.returncode == 0
	assert against_merge_base.stdout.strip() == ""
	# The old comparison with the base tip reports every wrapper the sync touched.
	against_tip = _run(checker, "detect", str(_extract(checker, consumer, synced, tmp_path / "tip")), str(head_dir))
	assert set(against_tip.stdout.strip().split(",")) == set(PRISTINE)


def test_pr_editing_a_wrapper_is_still_checked_against_merge_base(checker, consumer, tmp_path) -> None:
	old, _synced = _branch_behind_wrapper_sync(consumer)
	tampered = _render("ai-plan.yml", OTHER_SHA) + "# local tweak\n"
	head = _commit(consumer, {"ai-plan.yml": tampered}, "edit a wrapper")
	base_dir = _extract(checker, consumer, old, tmp_path / "mb")
	head_dir = _extract(checker, consumer, head, tmp_path / "h")
	detected = _run(checker, "detect", str(base_dir), str(head_dir))
	assert detected.stdout.strip() == "ai-plan.yml"
	# The changed wrapper then goes through the release comparison and fails.
	result = _run(checker, "compare", str(base_dir), str(head_dir), str(_rendered_dir(tmp_path, OTHER_SHA)), str(_profile(tmp_path, ["ai-clarify.yml", "ai-plan.yml"])), OTHER_SHA)
	assert result.returncode == 1
	assert "modified file=ai-plan.yml" in result.stdout.splitlines()


def test_wrapper_managed_only_on_the_base_tip_is_still_a_candidate(checker, consumer, tmp_path) -> None:
	"""The base made local.yml a managed wrapper after the branch was cut."""
	local = "name: local\non: push\njobs: {}\n"
	files = _pristine(OTHER_SHA)
	files["local.yml"] = local
	old = _commit(consumer, files, "local workflow")
	tip = _commit(consumer, {"local.yml": _render("ai-plan.yml", RELEASE_SHA)}, "local.yml becomes managed")
	_git(consumer, "checkout", "-q", "--detach", old)
	head = _commit(consumer, {"local.yml": local + "# pr edit\n"}, "edit local.yml")
	base_dir = _extract(checker, consumer, old, tmp_path / "mb")
	head_dir = _extract(checker, consumer, head, tmp_path / "h")
	tip_dir = _extract(checker, consumer, tip, tmp_path / "tip")
	# Merge base and head alone do not see local.yml as managed ...
	assert _run(checker, "detect", str(base_dir), str(head_dir)).stdout.strip() == ""
	# ... the base tip does, so the PR's edit to it is checked.
	assert _run(checker, "detect", str(base_dir), str(head_dir), str(tip_dir)).stdout.strip() == "local.yml"
	# A tip-managed file the PR leaves alone is not reported.
	untouched = _run(checker, "detect", str(base_dir), str(base_dir), str(tip_dir))
	assert untouched.returncode == 0 and untouched.stdout.strip() == ""


def test_pull_request_mode_resolves_the_merge_base_before_detect() -> None:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	trees = next(step for step in workflow["jobs"]["integrity"]["steps"] if step.get("id") == "trees")
	assert trees["env"]["MODE"] == "${{ steps.inputs.outputs.mode }}"
	assert trees["env"]["GH_TOKEN"] == "${{ github.token }}"
	run = trees["run"]
	head_extract = run.index('extract "${REPO_DIR}" "${HEAD_SHA}" "${WORK}/head"')
	mode_gate = run.index('if [ "${MODE}" = "pull_request" ]; then')
	compare_call = run.index('gh api "repos/${GITHUB_REPOSITORY}/compare/${BASE_SHA}...${HEAD_SHA}?per_page=1" > "${WORK}/compare.json"')
	parse = run.index('python3 -I "${INTEGRITY_PY}" merge-base "${WORK}/compare.json"')
	fetch = run.index('consumer_fetch "${MERGE_BASE_SHA}"')
	adopt = run.index('BASE_SHA="${MERGE_BASE_SHA}"')
	log = run.index("WORKFLOW_INTEGRITY outcome=compare_base source=${COMPARE_SOURCE} base=${BASE_SHA:-none} reason=${COMPARE_REASON}")
	base_extract = run.index('extract "${REPO_DIR}" "${BASE_SHA}" "${WORK}/base"')
	detect = run.index('"${INTEGRITY_PY}" detect')
	assert head_extract < mode_gate < compare_call < parse < fetch < adopt < log < base_extract < detect
	# The base tip still decides which files are managed (#10791 review).
	assert 'extract "${REPO_DIR}" "${BASE_SHA}" "${WORK}/base_tip"' in run and "COMPARE_REASON=base_tip_fetch_failed" in run
	assert 'DETECT_TIP_ARGS=("${WORK}/base_tip")' in run
	# Failures keep the base tip; the push-mode fallback block is unchanged.
	assert "COMPARE_SOURCE=base_tip" in run and "COMPARE_REASON=compare_failed" in run
	assert "COMPARE_REASON=merge_base_invalid" in run and "COMPARE_REASON=merge_base_fetch_failed" in run
	assert 'if [ -z "${BASE_SHA}" ] || ! consumer_fetch "${BASE_SHA}"; then' in run
	resolve = next(step for step in workflow["jobs"]["integrity"]["steps"] if step.get("id") == "inputs")["run"]
	assert 'MODE=push' in resolve and 'BASE_SHA="${PUSH_BEFORE}"' in resolve


# ── Sync side: ALLOW_WORKFLOW_EDITS no longer stops wrapper updates ───────

ASSET_STEPS = (
	"Apply canonical audit-gate assets",
	"Sync .claude/ assets from upstream",
	"Remove retired upstream files",
	"Sync top-level CLAUDE.md from upstream",
	"Sync changelog fragment assets from upstream",
	"Assemble changelog fragments",
	"Assemble agents.md fragments",
)


def test_sync_updates_wrappers_even_when_edits_are_opted_out() -> None:
	jobs = yaml.safe_load(UPDATE_WORKFLOWS.read_text(encoding="utf-8"))["jobs"]
	update = jobs["update-wrappers"]
	# Skipped only in the source repository (release smoke dispatch); consumers always sync wrappers.
	assert update["if"] == "${{ inputs.allow_workflow_edits != false || github.repository != 'shubhodeep1/coding-workflows' }}"
	steps = {step["name"]: step for step in update["steps"]}
	notice = steps["Report ignored wrapper opt-out"]
	assert notice["if"] == "${{ inputs.allow_workflow_edits == false }}"
	assert "WORKFLOW_EDITS_OPT_OUT outcome=ignored scope=managed_wrappers" in notice["run"]
	for name in ASSET_STEPS:
		assert steps[name]["if"] == "${{ inputs.allow_workflow_edits != false }}", name
	for name in ("Prepare immutable workflow wrappers", "Compare and update workflow wrappers"):
		assert "if" not in steps[name], name
	assert 'if ! cmp -s "$upstream_file" "$local_file"; then' in steps["Compare and update workflow wrappers"]["run"]
	reproduce = next(step for step in jobs["verify"]["steps"] if step["name"] == "Reproduce derived consumer files")
	assert reproduce["env"]["SYNC_NON_WRAPPER_ASSETS"] == "${{ inputs.allow_workflow_edits != false }}"
	run = reproduce["run"]
	assert run.index('if [ "${SYNC_NON_WRAPPER_ASSETS:-true}" != "true" ]; then') < run.index("apply_audit_gate_assets.py")


def test_templates_no_longer_advertise_the_wrapper_opt_out() -> None:
	for template in (REPO_ROOT / "workflow-templates").glob("*.yml"):
		text = template.read_text(encoding="utf-8")
		assert "To opt out of auto-updates" not in text, template.name
		assert "# IMPORTANT: This file is managed by coding-workflows and will be overwritten\n# by the update process." in text, template.name


# Agent web egress records (agent web egress plan Phase 4, Refs #10805): every
# job that runs a Claude or OpenCode agent uploads ${RUNNER_TEMP}/web-egress/
# as its last step (before a GH_PAT budget end step a contract test pins last).
WEB_EGRESS_UPLOAD_ACTION = "upload-web-egress-records"
WEB_EGRESS_UPLOAD_ACTION_FILE = REPO_ROOT / ".github" / "actions" / WEB_EGRESS_UPLOAD_ACTION / "action.yml"
WEB_EGRESS_UPLOAD_JOBS = {
	"alert-self-fix.yml": {"self-fix", "break-glass"},
	"alert-triage.yml": {"triage"},
	"check_failure_triage.yml": {"triage"},
	"clarify.yml": {"clarify"},
	"cs_investigate.yml": {"investigate"},
	"implement.yml": {"implement"},
	"issue_dedup_gate.yml": {"gate"},
	"issue_pr_status.yml": {"activation-verify"},
	"memory_maintenance.yml": {"memory_maintenance"},
	"orchestrate.yml": {"orchestrate"},
	"orchestrate_clarify_respond.yml": {"respond"},
	"orchestrate_poll.yml": {"poll", "claude_pool_daily_usage", "plan_autopilot"},
	"plan.yml": {"plan"},
	"review_autofix.yml": {"codex-agent"},
	"security-audit.yml": {"security-audit"},
	"sync-claude-live-copies.yml": {"sync"},
	"unblock_judge.yml": {"unblock-judge"},
	"validate.yml": {"validate"},
	"validation-refresh.yml": {"refresh"},
	"workflow-failure-heal-intake.yml": {"intake", "recovery-scan"},
	"workflow-log-analysis.yml": {"collect-logs", "weekly-retro", "analyze-commit-notify", "deep-audit", "api-redundancy"},
}
WEB_EGRESS_AGENT_ACTIONS = ("install-claude", "install-opencode", "claude-pool-token")
# A job whose every later step waits for its own gate keeps that gate on the
# upload step (tests/test_clarify_respond_standalone.py): when the gate says
# no, the support checkout holding the action never happens. Clarify and plan
# skip their support checkout on the label-missing hold (plan also on the
# rate-limited deferral), and validate stages the action in its own step.
WEB_EGRESS_UPLOAD_IF_OVERRIDES = {
	("orchestrate_clarify_respond.yml", "respond"): "always() && steps.check_orchestrator.outputs.respond == 'true'",
	("clarify.yml", "clarify"): "always() && steps.refctx.outputs.label_missing_hold != 'true'",
	("plan.yml", "plan"): "always() && steps.refctx.outputs.label_missing_hold != 'true' && steps.refctx.outputs.rate_limited_defer != 'true'",
	("validate.yml", "validate"): "always() && steps.web_egress_upload_action.outcome == 'success'",
}


def _web_egress_workflow_jobs(workflow_name: str) -> dict:
	text = (REPO_ROOT / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8")
	return yaml.safe_load(text)["jobs"]


def _web_egress_action_prefix(uses: str, action: str) -> str | None:
	suffix = f"/.github/actions/{action}"
	return uses[: -len(suffix)] if uses.endswith(suffix) else None


def test_agent_jobs_upload_web_egress_records() -> None:
	assert sum(len(jobs) for jobs in WEB_EGRESS_UPLOAD_JOBS.values()) == 29
	for workflow_name, job_ids in sorted(WEB_EGRESS_UPLOAD_JOBS.items()):
		jobs = _web_egress_workflow_jobs(workflow_name)
		for job_id in sorted(job_ids):
			steps = jobs[job_id]["steps"]
			uploads = [
				index for index, step in enumerate(steps)
				if _web_egress_action_prefix(step.get("uses") or "", WEB_EGRESS_UPLOAD_ACTION) is not None
			]
			assert len(uploads) == 1, (workflow_name, job_id)
			upload = steps[uploads[0]]
			assert upload["name"] == "Upload web egress records", (workflow_name, job_id)
			assert upload["if"] == WEB_EGRESS_UPLOAD_IF_OVERRIDES.get((workflow_name, job_id), "always()"), (workflow_name, job_id)
			assert upload["continue-on-error"] is True, (workflow_name, job_id)
			assert set(upload) == {"name", "if", "continue-on-error", "uses"}, (workflow_name, job_id)
			install_prefixes = {
				prefix for step in steps
				if (prefix := _web_egress_action_prefix(step.get("uses") or "", "install-claude")) is not None
			}
			expected_prefix = install_prefixes.pop() if install_prefixes else "."
			assert not install_prefixes, (workflow_name, job_id)
			assert _web_egress_action_prefix(upload["uses"], WEB_EGRESS_UPLOAD_ACTION) == expected_prefix, (workflow_name, job_id)
			if expected_prefix == "./.codex-workflow-src":
				# The action must actually be under that path: a full support
				# checkout there, or a step that stages the action by name.
				assert any(
					(step.get("with") or {}).get("path") == ".codex-workflow-src"
					and "sparse-checkout" not in (step.get("with") or {})
					or WEB_EGRESS_UPLOAD_ACTION in (step.get("run") or "")
					for step in steps[:uploads[0]]
				), (workflow_name, job_id)
			# Only agent-free bookkeeping may follow the upload: the GH_PAT
			# budget end line and (issue #12530) the read-only GitHub App
			# token cleanup, so the upload still sees every agent's records.
			for later in steps[uploads[0] + 1:]:
				assert re.fullmatch(
					r"Record GH_PAT budget at .+ end|Clean up read-only GitHub App token",
					later.get("name") or "",
				), (workflow_name, job_id, later.get("name"))


def test_agent_job_registry_covers_every_agent_job() -> None:
	for workflow_name, job_ids in sorted(WEB_EGRESS_UPLOAD_JOBS.items()):
		jobs = _web_egress_workflow_jobs(workflow_name)
		assert job_ids <= set(jobs), workflow_name
		for job_id, job in jobs.items():
			steps = job.get("steps") or []
			runs_agent = any(
				_web_egress_action_prefix(step.get("uses") or "", action) is not None
				for step in steps for action in WEB_EGRESS_AGENT_ACTIONS
			)
			if runs_agent:
				assert job_id in job_ids, f"{workflow_name} job {job_id} runs an agent but does not upload web egress records"
			if job_id not in job_ids:
				assert not any(
					_web_egress_action_prefix(step.get("uses") or "", WEB_EGRESS_UPLOAD_ACTION) is not None for step in steps
				), (workflow_name, job_id)


def test_upload_web_egress_records_action_contract() -> None:
	action = yaml.safe_load(WEB_EGRESS_UPLOAD_ACTION_FILE.read_text(encoding="utf-8"))
	assert "inputs" not in action and "outputs" not in action
	assert action["runs"]["using"] == "composite"
	steps = action["runs"]["steps"]
	assert len(steps) == 1
	pins = set()
	for workflow in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
		pins.update(int(found) for found in re.findall(r"actions/upload-artifact@v(\d+)\b", workflow.read_text(encoding="utf-8")))
	assert pins
	assert steps[0]["uses"] == f"actions/upload-artifact@v{max(pins)}"
	assert steps[0]["if"] == "always()"
	assert steps[0]["with"] == {
		"name": "web-egress-${{ github.run_id }}-${{ github.job }}-${{ github.run_attempt }}",
		"path": "${{ runner.temp }}/web-egress/",
		"if-no-files-found": "ignore",
		"retention-days": 7,
	}
	assert "env" not in steps[0] and "secrets." not in WEB_EGRESS_UPLOAD_ACTION_FILE.read_text(encoding="utf-8")


def test_check_failure_triage_trim_keeps_upload_action() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "check_failure_triage.yml").read_text(encoding="utf-8")
	trim = text.split("# The Claude credential step's post action", 1)[1].split("\n      - name: ", 1)[0]
	assert "! -name claude-pool-token ! -name upload-web-egress-records -exec rm -rf {} +" in trim
	assert "! -name upload-web-egress-records -exec rm -rf {} +" in trim.split("elif ", 1)[1]
	assert "[ ! -L .codex-workflow-src/.github/actions/upload-web-egress-records ]" in trim


# ── Consumer tree fetch transport retry (#12751) ─────────────────────────

CONSUMER_HEAD_FETCH_LINE = 'consumer_fetch "${HEAD_SHA}" || error_out head_fetch_failed'
CONSUMER_FETCH_CALLERS = (
	CONSUMER_HEAD_FETCH_LINE,
	'elif ! consumer_fetch "${MERGE_BASE_SHA}"; then',
	'elif ! consumer_fetch "${BASE_SHA}" || ! python3 -I "${INTEGRITY_PY}" extract "${REPO_DIR}" "${BASE_SHA}" "${WORK}/base_tip" >/dev/null; then',
	'elif [ -z "${BASE_SHA}" ] || ! consumer_fetch "${BASE_SHA}"; then',
	'if consumer_fetch "refs/heads/${DEFAULT_BRANCH}"; then',
)

CONSUMER_GIT_STUB = r"""#!/usr/bin/env bash
while :; do
  case "${1:-}" in
    -c|-C) shift 2 ;;
    *) break ;;
  esac
done
sub="${1:-}"
case "$sub" in
  init) exit 0 ;;
  fetch)
    echo fetch >> "${CONSUMER_STUB_STATE}/calls.log"
    case "${CONSUMER_STUB_FETCH_MODE:-}" in
      missing) echo "fatal: remote error: upload-pack: not our ref ${!#}" >&2; exit 128 ;;
      forbidden) echo "fatal: unable to access 'https://github.com/o/r.git/': The requested URL returned error: 403" >&2; exit 128 ;;
      auth) echo "fatal: Authentication failed for 'https://github.com/o/r.git/'" >&2; exit 128 ;;
    esac
    f="${CONSUMER_STUB_STATE}/fetch_fails"
    n="$(cat "$f" 2>/dev/null || echo "${CONSUMER_STUB_FETCH_FAILS:-0}")"
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$f"
      echo "fatal: unable to access 'https://github.com/o/r.git/': GnuTLS, handshake failed" >&2
      exit 128
    fi
    echo 0 > "$f"
    exit 0 ;;
  *) echo "unexpected git $sub" >&2; exit 2 ;;
esac
"""

CONSUMER_SLEEP_STUB = """#!/usr/bin/env bash
echo "$1" >> "${SLEEP_LOG}"
"""


def _trees_run() -> str:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	return next(step for step in workflow["jobs"]["integrity"]["steps"] if step.get("id") == "trees")["run"]


def _trees_head_fetch_script(driver: str = "") -> str:
	run = _trees_run()
	assert run.splitlines()[0] == "set -euo pipefail"
	assert run.count(CONSUMER_HEAD_FETCH_LINE) == 1
	end = run.index(CONSUMER_HEAD_FETCH_LINE) + len(CONSUMER_HEAD_FETCH_LINE)
	return run[:end] + "\n" + (driver + "\n" if driver else "") + "echo HEAD_FETCH_OK\n"


def _run_consumer_fetch(tmp_path: Path, driver: str = "", **stub_env: str):
	if not shutil.which("bash"):
		pytest.skip("bash is required")
	stubs = tmp_path / "bin"
	stubs.mkdir()
	(stubs / "git").write_text(CONSUMER_GIT_STUB, encoding="utf-8")
	(stubs / "sleep").write_text(CONSUMER_SLEEP_STUB, encoding="utf-8")
	for stub in stubs.iterdir():
		stub.chmod(0o755)
	state = tmp_path / "state"
	state.mkdir()
	work = tmp_path / "work"
	work.mkdir()
	gh_output = tmp_path / "github_output"
	gh_output.write_text("", encoding="utf-8")
	script = tmp_path / "trees.sh"
	script.write_text(_trees_head_fetch_script(driver), encoding="utf-8")
	env = dict(os.environ)
	env.update({
		"PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
		"CONSUMER_STUB_STATE": str(state),
		"SLEEP_LOG": str(tmp_path / "sleep.log"),
		"GITHUB_OUTPUT": str(gh_output),
		"GITHUB_REPOSITORY": "o/r",
		"GH_TOKEN": "SECRETTOKEN",
		"WORK": str(work),
		"MODE": "pull_request",
		"HEAD_SHA": RELEASE_SHA,
		"BASE_SHA": OTHER_SHA,
		"DEFAULT_BRANCH": "main",
		**stub_env,
	})
	result = subprocess.run(["bash", str(script)], cwd=work, env=env, capture_output=True, text=True, timeout=60)
	sleep_log = tmp_path / "sleep.log"
	sleeps = sleep_log.read_text(encoding="utf-8").split() if sleep_log.exists() else []
	calls_log = state / "calls.log"
	calls = calls_log.read_text(encoding="utf-8").split() if calls_log.exists() else []
	return result, sleeps, calls, gh_output.read_text(encoding="utf-8")


def _retry_lines(stderr: str) -> list:
	return [line for line in stderr.splitlines() if line.startswith("WORKFLOW_INTEGRITY_RETRY")]


def test_consumer_fetch_recovers_one_transport_failure(tmp_path) -> None:
	result, sleeps, calls, _ = _run_consumer_fetch(tmp_path, CONSUMER_STUB_FETCH_FAILS="1")
	assert result.returncode == 0, result.stdout + result.stderr
	assert "HEAD_FETCH_OK" in result.stdout
	assert sleeps == ["5"]
	assert calls == ["fetch", "fetch"]
	assert _retry_lines(result.stderr) == ["WORKFLOW_INTEGRITY_RETRY call=consumer_fetch attempt=2"]


def test_consumer_fetch_three_transport_failures_keep_head_fetch_failed(tmp_path) -> None:
	result, sleeps, calls, gh_output = _run_consumer_fetch(tmp_path, CONSUMER_STUB_FETCH_FAILS="9")
	assert result.returncode == 1, result.stdout + result.stderr
	assert "HEAD_FETCH_OK" not in result.stdout
	assert "::error::WORKFLOW_INTEGRITY outcome=error reason=head_fetch_failed" in result.stdout
	assert "outcome=error" in gh_output.splitlines()
	assert "reason=head_fetch_failed" in gh_output.splitlines()
	assert sleeps == ["5", "15"]
	assert calls == ["fetch", "fetch", "fetch"]
	assert _retry_lines(result.stderr) == [
		"WORKFLOW_INTEGRITY_RETRY call=consumer_fetch attempt=2",
		"WORKFLOW_INTEGRITY_RETRY call=consumer_fetch attempt=3",
	]


@pytest.mark.parametrize("mode", ["missing", "forbidden", "auth"])
def test_consumer_fetch_permanent_error_fails_on_first_attempt(tmp_path, mode) -> None:
	result, sleeps, calls, gh_output = _run_consumer_fetch(tmp_path, CONSUMER_STUB_FETCH_MODE=mode)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "::error::WORKFLOW_INTEGRITY outcome=error reason=head_fetch_failed" in result.stdout
	assert "reason=head_fetch_failed" in gh_output.splitlines()
	assert calls == ["fetch"]
	assert sleeps == []
	assert _retry_lines(result.stderr) == []


def test_consumer_fetch_logs_git_error_without_auth_header(tmp_path) -> None:
	result, _sleeps, _calls, gh_output = _run_consumer_fetch(tmp_path, CONSUMER_STUB_FETCH_FAILS="9")
	assert "GnuTLS, handshake failed" in result.stderr
	header = base64.b64encode(b"x-access-token:SECRETTOKEN").decode()
	for text in (result.stdout, result.stderr, gh_output):
		assert "SECRETTOKEN" not in text
		assert header not in text
		assert "extraheader" not in text


def test_consumer_fetch_returns_only_zero_or_one(tmp_path) -> None:
	driver = 'if consumer_fetch "${BASE_SHA}"; then echo rc=0; else echo rc=$?; fi'
	# The head fetch succeeds; every later fetch fails (exit 128 from git).
	result, _sleeps, calls, _ = _run_consumer_fetch(
		tmp_path,
		driver=driver.replace("if consumer_fetch", 'echo 9 > "${CONSUMER_STUB_STATE}/fetch_fails"; if consumer_fetch'),
	)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "rc=1" in result.stdout.splitlines()
	assert "rc=128" not in result.stdout
	assert calls == ["fetch", "fetch", "fetch", "fetch"]


def test_consumer_fetch_retry_pattern_matches_release_fetch() -> None:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	steps = {step.get("id"): step for step in workflow["jobs"]["integrity"]["steps"]}
	trees = steps["trees"]["run"]
	fetch = steps["fetch"]["run"]
	ours = re.search(r"^CONSUMER_FETCH_MISSING_REF_RE=(.+)$", trees, re.M)
	theirs = re.search(r"^INTEGRITY_MISSING_REF_RE=(.+)$", fetch, re.M)
	assert ours and theirs
	assert ours.group(1) == theirs.group(1)
	assert re.search(r"^CONSUMER_FETCH_RETRY_WAITS=\(5 15\)$", trees, re.M)
	assert re.search(r"^INTEGRITY_GIT_RETRY_WAITS=\(5 15\)$", fetch, re.M)
	body = trees[trees.index("consumer_fetch() {"):]
	body = body[:body.index("\n}\n")]
	assert "2>/dev/null" not in body.replace('"${CONSUMER_FETCH_ERR}" 2>/dev/null', "")
	assert "call=consumer_fetch" in body
	assert '"$@"' not in body and "set -x" not in trees
	assert "return 0" in body and "return 1" in body
	for caller in CONSUMER_FETCH_CALLERS:
		assert trees.count(caller) == 1, caller
	# The release fetch step keeps its own names (#12751 item 5).
	for name in ("integrity_git_retry()", "INTEGRITY_GIT_ERR=", "call=${igr_call}"):
		assert name in fetch, name


# --- Issue #12798: follow-after-merge switch and wiring ----------------------

_FOLLOW_SWITCH_LINE = "CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED: ${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}"
_HOLD_SWITCH_LINE = "CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED: ${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}"


@pytest.mark.parametrize("workflow", ["review_autofix.yml", "orchestrate_poll.yml", "cancel_on_pr_close.yml", "implement.yml"])
def test_follow_switch_is_wired_next_to_every_premerge_hold_switch(workflow: str) -> None:
	lines = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8").splitlines()
	hold = [index for index, line in enumerate(lines) if line.strip() == _HOLD_SWITCH_LINE]
	assert hold, workflow
	for index in hold:
		indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
		assert lines[index + 1] == indent + _FOLLOW_SWITCH_LINE, f"{workflow}:{index + 2}"


def test_implement_installs_the_trusted_helper_and_runs_follow_normalize_before_the_commit() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "implement.yml").read_text(encoding="utf-8")
	assert 'install -m 0644 .codex-workflow-src/scripts/sync_claude_live_copies.py "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR}/sync_claude_live_copies.py"' in text
	steps = yaml.safe_load(text)["jobs"]
	commit = next(
		step for job in steps.values() for step in job.get("steps", []) if step.get("id") == "commit_changes"
	)
	run = commit["run"]
	assert run.index("follow-normalize") < run.index("implement_commit_changes.sh")
	assert '"${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}/sync_claude_live_copies.py"' in run
	assert "--phase implement" in run
	assert commit["env"]["CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED"] == "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}"


@pytest.mark.parametrize("workflow", ["test-and-mark-stable.yml", "mark-stable.yml"])
def test_release_gate_asset_step_prepares_only_the_follow_class(workflow: str) -> None:
	jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
	step = next(step for step in jobs["validate-scripts"]["steps"] if step.get("name") == "Claude asset tests (CLAUDE.md, .claude hooks, scripts, commands)")
	assert step["env"]["CLAUDE_LIVE_PREPARE_SCOPE"] == "follow"
	# The follow rule is active only where the hold switch is on, so both reach the helper.
	assert step["env"]["CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED"] == "${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}"
	assert step["run"].index("bash scripts/ci_prepare_template_live_copies.sh") < step["run"].index("tests/test_claude_template_live_parity.py")


def test_delta_ci_and_prepush_gate_prepare_the_follow_class_without_history() -> None:
	"""Issue #12798: the push-to-main delta jobs and the implement pre-push gate prepare follow-class live copies."""
	delta = (REPO_ROOT / "scripts" / "ci_main_delta.sh").read_text(encoding="utf-8")
	run_tests = delta[delta.index("ci_main_delta_run_tests()"):delta.index("ci_main_delta_shard_invalid()")]
	assert "grep -Fxq 'tests/test_claude_template_live_parity.py'" in run_tests
	assert "CLAUDE_LIVE_PREPARE_SCOPE=follow PYTHONDONTWRITEBYTECODE=1 bash scripts/ci_prepare_template_live_copies.sh" in run_tests
	# run-shard runs its slice through run-tests, so both delta jobs are covered.
	assert 'ci_main_delta_run_tests "${shard_index}/${shard_count}"' in delta
	gate = (REPO_ROOT / "scripts" / "prepush_test_gate_run.sh").read_text(encoding="utf-8")
	prepare = gate.index('"${support}/sync_claude_live_copies.py" --root "${source_real}"')
	assert "sync --dry-run --follow-class-only --before HEAD --after HEAD" in gate[prepare:prepare + 300]
	# On the throwaway PR tree, before its one-commit repository is built.
	assert gate.index('root}/source/${overlay}') < prepare < gate.index("fresh, local, one-commit Git repository")
	# Every path that runs the wrapper stages the trusted helper beside it.
	review_gate = (REPO_ROOT / "scripts" / "review_autofix_step_prepush_test_gate.sh").read_text(encoding="utf-8")
	assert 'install -m 0644 "${helper}" "${copy_dir}/sync_claude_live_copies.py"' in review_gate
	implement_gate = (REPO_ROOT / "scripts" / "implement_step_prepush_test_gate.sh").read_text(encoding="utf-8")
	assert 'install -m 0644 "${found}" "${fallback}/sync_claude_live_copies.py"' in implement_gate
	assert 'gate_log "outcome=note reason=claude_follow_helper_absent"' in gate
	jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]
	for job, name in (("tests-main-delta", "Run the delta tests"), ("tests-main-delta-shards", "Run the delta test shard")):
		step = next(step for step in jobs[job]["steps"] if step.get("name") == name)
		assert step["env"]["CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED"] == "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}", job
		assert step["env"]["CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED"] == "${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}", job


def test_review_prompts_drop_the_follow_sentence_when_the_rule_is_off() -> None:
	"""Issue #12798: `false` also removes the follow guidance from the reviewer and consolidator prompts and the editor."""
	sentence = "template inside a PR is expected (it follows after the merge)"
	for prompt in ("review-reviewer-checklist.txt", "review-consolidator.txt"):
		assert sentence in (REPO_ROOT / "prompts" / prompt).read_text(encoding="utf-8"), prompt
	for script in ("review_run_reviewers.sh", "review_consolidate.sh"):
		text = (REPO_ROOT / "scripts" / script).read_text(encoding="utf-8")
		assert f"grep -v -F '{sentence}'" in text, script
	jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8"))["jobs"]
	env = jobs["codex-agent"]["env"]
	assert env["CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED"] == "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}"
	assert env["CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED"] == "${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}"
