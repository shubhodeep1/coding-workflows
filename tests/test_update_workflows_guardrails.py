#!/usr/bin/env python3
"""Contract checks for update_workflows guardrail behavior."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from workflow_wrapper_refs import pin_reusable_workflow_refs, validate_release_sha  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import agents_text as _agents_text_with_fragments  # noqa: E402


UPDATE_WORKFLOWS_WF = REPO_ROOT / ".github" / "workflows" / "update_workflows.yml"
WORKFLOW_TEMPLATES_DIR = REPO_ROOT / "workflow-templates"
WORKFLOW_PROFILE_DIR = WORKFLOW_TEMPLATES_DIR / "profiles"
README_MD = REPO_ROOT / "README.md"
AGENTS_MD = REPO_ROOT / "agents.md"
SEED_COMMANDS = (
	REPO_ROOT / ".claude" / "commands" / "seed-repo.md",
	REPO_ROOT / "workflow-templates" / ".claude" / "commands" / "seed-repo.md",
)
VALID_RELEASE_SHA = "0123456789abcdef0123456789abcdef01234567"


def _workflow_text() -> str:
	return UPDATE_WORKFLOWS_WF.read_text(encoding="utf-8")


def _manifest_lines(name: str) -> list[str]:
	return [
		line.strip()
		for line in (WORKFLOW_PROFILE_DIR / name).read_text(encoding="utf-8").splitlines()
		if line.strip()
	]


def _agents_profile_line(profile: str) -> str:
	return (
		f"PROFILE.name={profile} "
		f"manifest=workflow-templates/profiles/{profile}.txt "
		f"wrappers={','.join(_manifest_lines(f'{profile}.txt'))}"
	)


def test_profile_manifests_match_contracts() -> None:
	core = [
		"ai-clarify.yml",
		"ai-plan.yml",
		"ai-implement.yml",
		"ai-review.yml",
		"ai-issue-pr-status.yml",
		"ai-cancel-on-pr-close.yml",
		"ai-orchestrate-clarify-respond.yml",
		# Every profile ships the managed-wrapper integrity check.
		"ai-workflow-integrity.yml",
	]
	standard = core[:-2] + [
		"ai-orchestrate.yml",
		"ai-orchestrate-poll.yml",
		core[-2],
		"ai-validate.yml",
		"ai-sync-labels.yml",
		"review_rb_judge_dispatch.yml",
		"unblock_judge_dispatch.yml",
		"ai-workflow-integrity.yml",
	]
	full = sorted(path.name for path in WORKFLOW_TEMPLATES_DIR.glob("*.yml"))

	assert _manifest_lines("core.txt") == core
	assert _manifest_lines("standard.txt") == standard
	assert _manifest_lines("full.txt") == full
	assert "ai-update-workflows.yml" in _manifest_lines("full.txt")
	assert all("/" not in entry for entry in _manifest_lines("full.txt"))


def test_install_profile_docs_and_agents_contracts() -> None:
	readme = README_MD.read_text(encoding="utf-8")
	manual_bootstrap = readme.split("### 2. Create wrapper workflows", 1)[1].split("#### Optional wrappers", 1)[0]
	assert "ai-orchestrate-clarify-respond.yml" in manual_bootstrap
	assert "STANDALONE_CLARIFY_RESPOND_ENABLED=false" in manual_bootstrap
	assert "#### Install profiles" in readme
	assert "`WORKFLOW_PROFILE` repository variable" in readme
	assert "[`workflow-templates/profiles/core.txt`](workflow-templates/profiles/core.txt)" in readme
	assert "[`workflow-templates/profiles/standard.txt`](workflow-templates/profiles/standard.txt)" in readme
	assert "[`workflow-templates/profiles/full.txt`](workflow-templates/profiles/full.txt)" in readme
	assert "Profile downgrades are non-destructive:" in readme

	agents = _agents_text_with_fragments()
	assert "## Workflow install profiles" in agents
	assert "PROFILE.default=full" in agents
	assert _agents_profile_line("core") in agents
	assert _agents_profile_line("standard") in agents
	assert _agents_profile_line("full") in agents


def test_fail_fast_validation_precedes_any_copy_mutation() -> None:
	wf = _workflow_text()
	assert '[ -n "${UPSTREAM_DIR}" ] || fail_with_reason "ERR_UPSTREAM_DIR_EMPTY"' in wf
	assert '- name: Prepare immutable workflow wrappers' in wf
	assert 'python3 "${RENDERER}"' in wf
	assert 'cp "$upstream_file" "$local_file"' in wf
	assert wf.index('- name: Prepare immutable workflow wrappers') < wf.index('- name: Apply canonical audit-gate assets')
	assert wf.index('[ -n "${UPSTREAM_DIR}" ] || fail_with_reason "ERR_UPSTREAM_DIR_EMPTY"') < wf.index('cp "$upstream_file" "$local_file"')


def test_guardrail_reason_codes_and_outputs_are_declared() -> None:
	wf = _workflow_text()
	assert 'fail_with_reason() {' in wf
	assert "local detail_sanitized=\"${detail//$'\\r'/ }\"" in wf
	assert "detail_sanitized=\"${detail_sanitized//$'\\n'/ }\"" in wf
	assert 'echo "validation_ok=false" >> "$GITHUB_OUTPUT"' in wf
	assert 'ERR_TEMPLATE_COPY_FAILED' in wf
	assert 'cp "$upstream_file" "$local_file" || fail_with_reason "ERR_TEMPLATE_COPY_FAILED"' in wf
	assert 'echo "validation_ok=true" >> "$GITHUB_OUTPUT"' in wf
	assert wf.index('cp "$upstream_file" "$local_file" || fail_with_reason "ERR_TEMPLATE_COPY_FAILED"') < wf.index('echo "validation_ok=true" >> "$GITHUB_OUTPUT"')
	assert 'echo "failure_reason_code=' in wf
	assert 'echo "failure_reason_detail=' in wf
	assert 'ERR_UPSTREAM_DIR_EMPTY' in wf
	assert 'ERR_UPSTREAM_DIR_MISSING' in wf
	assert 'ERR_UPSTREAM_TEMPLATES_EMPTY' in wf
	assert 'ERR_UPSTREAM_SELF_TEMPLATE_MISSING' in wf
	assert 'ERR_LOCAL_WORKFLOW_DIR_MISSING' in wf
	assert 'ERR_LOCAL_WORKFLOW_DIR_NOT_WRITABLE' in wf
	assert 'ERR_PROFILE_MANIFEST_DIR_MISSING' in wf
	assert 'ERR_WORKFLOW_PROFILE_UNKNOWN' in wf
	assert 'ERR_PROFILE_TEMPLATE_MISSING' in wf
	assert 'ERR_WORKFLOW_PROFILE_EMPTY' in wf
	assert 'ERR_LOCAL_TARGET_IS_DIRECTORY' in wf
	assert 'ERR_LOCAL_TARGET_NOT_WRITABLE' in wf
	assert 'if [ "$filename" = "$SELF_TEMPLATE" ] && [ ! -e "$local_file" ]; then' in wf
	directory_guard = 'if [ -e "$local_file" ] && [ -d "$local_file" ]; then'
	writable_guard = 'if [ -e "$local_file" ] && [ ! -w "$local_file" ]; then'
	assert directory_guard in wf
	assert writable_guard in wf
	assert wf.index('if [ "$filename" = "$SELF_TEMPLATE" ] && [ ! -e "$local_file" ]; then') < wf.index(directory_guard)
	assert wf.index(directory_guard) < wf.index(writable_guard)
	assert '- name: Apply canonical audit-gate assets' in wf
	assert 'python3 "${UPSTREAM_DIR}/../scripts/apply_audit_gate_assets.py"' in wf
	assert '--contract-root "${CONTRACT_DIR}"' in wf
	assert '--changed-files-file "${CHANGED_FILES_FILE}"' in wf
	assert "steps.update.outputs.has_updates == 'true' || steps.audit_gate.outputs.status == 'applied'" in wf
	assert 'git add -- "$changed_path"' in wf
	assert 'if git diff --cached --quiet; then' in wf
	assert 'if: steps.update.outputs.has_updates == \'true\' || steps.audit_gate.outputs.status == \'applied\'' in wf
	assert 'Audit-gate assets applied:' in wf
	assert 'SCRIPTS_DIR="scripts"' in wf
	assert 'git sparse-checkout set "${TEMPLATES_DIR}" "${SCRIPTS_DIR}"' in wf


def test_profile_selection_and_non_destructive_downgrade_contracts() -> None:
	wf = _workflow_text()
	assert "SELECTED_PROFILE=\"${{ vars.WORKFLOW_PROFILE != '' && vars.WORKFLOW_PROFILE || 'full' }}\"" in wf
	assert 'PROFILE_MANIFEST_DIR="${UPSTREAM_DIR}/profiles"' in wf
	assert 'PROFILE_MANIFEST="${PROFILE_MANIFEST_DIR}/${SELECTED_PROFILE}.txt"' in wf
	assert 'manifest_templates=()' in wf
	assert 'manifest_entry="${manifest_entry%$\'\\r\'}"' in wf
	assert 'manifest_entry="${manifest_entry#"${manifest_entry%%[![:space:]]*}"}"' in wf
	assert 'manifest_entry="${manifest_entry%"${manifest_entry##*[![:space:]]}"}"' in wf
	assert 'done < "${PROFILE_MANIFEST}"' in wf
	assert wf.count('for upstream_file in "${manifest_templates[@]}"; do') == 2
	assert 'rm "$local_file"' not in wf
	assert 'rm -f "$local_file"' not in wf
	assert 'git rm' not in wf
	assert 'find "${LOCAL_DIR}"' not in wf


def test_self_updater_is_refreshed_existing_only_for_every_profile() -> None:
	wf = _workflow_text()
	assert "ai-update-workflows.yml" not in _manifest_lines("core.txt")
	assert "ai-update-workflows.yml" not in _manifest_lines("standard.txt")
	assert "ai-update-workflows.yml" in _manifest_lines("full.txt")
	assert (
		'if [ "${self_template_selected}" != "true" ] && '
		'[ -e "${LOCAL_DIR}/${SELF_TEMPLATE}" ]; then'
	) in wf
	assert 'manifest_templates+=( "${RENDERED_DIR}/${SELF_TEMPLATE}" )' in wf
	assert 'if [ "$filename" = "$SELF_TEMPLATE" ] && [ ! -e "$local_file" ]; then' in wf
	assert wf.index('SKIPPED_FILES="${SKIPPED_FILES}${filename} (self-updater absent, skipped)\\n"') < wf.index(
		'cp "$upstream_file" "$local_file" || fail_with_reason "ERR_TEMPLATE_COPY_FAILED"'
	)


def test_release_payload_is_validated_but_current_stable_wins() -> None:
	wf = _workflow_text()
	assert 'DISPATCH_SHA: ${{ github.event.client_payload.sha || \'\' }}' in wf
	assert 'TEMPLATES_REF="refs/tags/stable"' in wf
	assert 'git fetch --force --no-tags --depth 1 origin "${TEMPLATES_REF}"' in wf
	assert 'UPSTREAM_SHA="$(git rev-parse \'FETCH_HEAD^{commit}\')"' in wf
	assert '[[ ! "${DISPATCH_SHA}" =~ ^[0-9a-fA-F]{40}$ ]]' in wf
	assert '::warning::coding-workflows-stable-released payload is missing a valid 40-character sha;' in wf
	assert '::error::coding-workflows-stable-released payload is missing' not in wf
	assert 'elif [ "${DISPATCH_SHA,,}" != "${UPSTREAM_SHA}" ]; then' in wf
	assert "current stable wins" in wf
	assert '--sha "${UPSTREAM_SHA}"' in wf


def test_failure_summary_contract_is_present() -> None:
	wf = _workflow_text()
	assert '- name: Summary' in wf
	assert 'if: always()' in wf
	assert 'ERR_TEMPLATE_FETCH_FAILED' in wf
	assert 'ERR_UNCATEGORIZED_FAILURE' in wf
	assert 'FAILURE_REASON_FILE="/tmp/update_workflows_failure_reason.txt"' in wf
	assert "printf '%s\\n%s\\n' \"${code}\" \"${detail_sanitized}\" > \"${FAILURE_REASON_FILE}\"" in wf
	assert 'IFS= read -r FAILURE_REASON_CODE < "${FAILURE_REASON_FILE}"' in wf
	assert "FAILURE_REASON_DETAIL=\"$(sed -n '2p' " in wf
	assert '"${FAILURE_REASON_FILE}" 2>/dev/null || true)"' in wf
	assert 'Failure reason code:' in wf
	assert 'Failure reason detail:' in wf
	assert 'Failure reason artifact:' in wf


def _update_workflows_run_bodies() -> list[tuple[str, str]]:
	"""Return (step name, run body) for every step in update_workflows.yml."""
	try:
		import yaml
	except ImportError:
		import pytest

		pytest.skip("PyYAML is not installed")
	workflow = yaml.safe_load(_workflow_text())
	bodies: list[tuple[str, str]] = []
	for job_id, job in (workflow.get("jobs") or {}).items():
		for index, step in enumerate((job or {}).get("steps") or []):
			if isinstance(step, dict) and isinstance(step.get("run"), str):
				bodies.append((str(step.get("name") or f"{job_id}[{index}]"), step["run"]))
	return bodies


# Issue #11658: in a literal `run: |` block, `\\`` reaches bash unchanged, and
# inside double quotes bash folds `\\` to one backslash and then starts a
# command substitution at the backtick, so the summary ran the reason code as a
# command (`ERR_TEMPLATE_FETCH_FAILED\: command not found`).
_DOUBLE_ESCAPED_BACKTICK_RE = re.compile(r'"[^"]*\\\\`')


def test_summary_run_bodies_have_no_double_escaped_backticks() -> None:
	offenders = [
		f"{name}: {line.strip()}"
		for name, body in _update_workflows_run_bodies()
		for line in body.splitlines()
		if _DOUBLE_ESCAPED_BACKTICK_RE.search(line)
	]
	assert not offenders, f"double-escaped backticks inside double quotes run as commands: {offenders}"


def test_failure_summary_lines_write_literal_backticks(tmp_path: Path) -> None:
	bash = shutil.which("bash")
	if not bash:
		import pytest

		pytest.skip("bash is not available")
	summary_bodies = [body for name, body in _update_workflows_run_bodies() if name == "Summary"]
	assert len(summary_bodies) == 1, "Summary step not found exactly once"
	lines = [
		line.strip()
		for line in summary_bodies[0].splitlines()
		if line.strip().startswith("echo")
		and ("Failure reason code:" in line or "Failure reason artifact:" in line)
	]
	assert len(lines) >= 4, lines
	summary_file = tmp_path / "summary.md"
	missing_reason_file = tmp_path / "no-such-reason.txt"
	env = {
		"PATH": "/usr/bin:/bin",
		"GITHUB_STEP_SUMMARY": str(summary_file),
		"FAILURE_REASON_CODE": "ERR_TEMPLATE_FETCH_FAILED",
		"FAILURE_REASON_FILE": str(missing_reason_file),
		"SYNC_VERIFY_REASON_CODE": "ERR_SYNC_MANIFEST_SIGNATURE",
		"VERIFY_REASON_FILE": str(missing_reason_file),
	}
	result = subprocess.run(
		[bash, "-c", "\n".join(lines) + "\n"],
		env=env,
		capture_output=True,
		text=True,
		timeout=30,
		check=False,
	)
	summary = summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""
	assert "`ERR_TEMPLATE_FETCH_FAILED`" in summary, summary
	assert f"`{missing_reason_file}`" in summary, summary
	assert "command not found" not in result.stderr, result.stderr
	assert result.stderr == "", result.stderr


def test_success_path_contracts_are_preserved() -> None:
	wf = _workflow_text()
	# allow_workflow_edits no longer skips the job; it gates only the
	# non-wrapper asset steps and logs a deprecation line (Q2).
	assert "\n    if: ${{ inputs.allow_workflow_edits != false }}\n" not in wf
	assert "WORKFLOW_EDITS_OPT_OUT outcome=ignored scope=managed_wrappers" in wf
	assert 'SELF_TEMPLATE="ai-update-workflows.yml"' in wf
	assert 'SKIPPED_FILES="${SKIPPED_FILES}${filename} (self-updater absent, skipped)\\n"' in wf
	assert '[ -e "${LOCAL_DIR}/${SELF_TEMPLATE}" ]' in wf
	assert 'manifest_templates+=( "${RENDERED_DIR}/${SELF_TEMPLATE}" )' in wf
	assert 'SKIPPED_LIST=$(cat /tmp/skipped_files.txt)' in wf
	assert "printf '%b' \"$UPDATED_FILES\" > /tmp/updated_files.txt" in wf
	assert "printf '%b' \"$CREATED_FILES\" > /tmp/created_files.txt" in wf
	assert "printf '%b' \"$SKIPPED_FILES\" > /tmp/skipped_files.txt" in wf
	assert '**Skipped files:**' in wf
	assert '**Audit gate files:**' in wf
	assert '- **Audit gate status:** ${AUDIT_GATE_STATUS:-unknown}' in wf
	assert '- **Audit gate package script action:** ${AUDIT_GATE_SCRIPT_ACTION:-unknown}' in wf
	assert '- **Audit gate changed files:** ${AUDIT_GATE_CHANGED_COUNT:-0}' in wf
	assert "if: steps.update.outputs.has_updates == 'true'" in wf
	assert "ALLOW_WORKFLOW_EDITS='\\''false'\\'' only skips other assets." in wf


def test_wrapper_ref_renderer_contract() -> None:
	template_text = """jobs:
  first:
    uses: shubhodeep1/coding-workflows/.github/workflows/clarify.yml@stable
  second:
    uses: shubhodeep1/coding-workflows/.github/workflows/plan.yml@stable # old marker
  third:
    uses: actions/checkout@stable
# shubhodeep1/coding-workflows/.github/workflows/comment.yml@stable
"""
	rendered_text = pin_reusable_workflow_refs(template_text, VALID_RELEASE_SHA.upper())
	expected_suffix = f"@{VALID_RELEASE_SHA} # stable"
	assert rendered_text.count(expected_suffix) == 2
	assert "uses: actions/checkout@stable" in rendered_text
	assert "# shubhodeep1/coding-workflows/.github/workflows/comment.yml@stable" in rendered_text
	assert validate_release_sha(VALID_RELEASE_SHA.upper()) == VALID_RELEASE_SHA

	for invalid_sha in ("", "a" * 39, "g" * 40, "a" * 41):
		try:
			validate_release_sha(invalid_sha)
		except ValueError:
			pass
		else:
			raise AssertionError(f"invalid SHA was accepted: {invalid_sha!r}")

	try:
		pin_reusable_workflow_refs("uses: actions/checkout@v5\n", VALID_RELEASE_SHA)
	except ValueError as exc:
		assert "no coding-workflows" in str(exc)
	else:
		raise AssertionError("template without a reusable-workflow ref was accepted")


def test_every_wrapper_template_renders_to_an_immutable_ref() -> None:
	templates = sorted(WORKFLOW_TEMPLATES_DIR.glob("*.yml"))
	# 20: ai-lint-plan-activation-gates.yml (#12840) joined the full profile.
	assert len(templates) == 20
	for template_path in templates:
		rendered_text = pin_reusable_workflow_refs(
			template_path.read_text(encoding="utf-8"),
			VALID_RELEASE_SHA,
		)
		assert "shubhodeep1/coding-workflows/.github/workflows/" in rendered_text
		assert ".yml@stable" not in rendered_text
		assert f"@{VALID_RELEASE_SHA} # stable" in rendered_text


_TEMPLATE_USES_LINE_RE = re.compile(r"^[ \t]*(?:-[ \t]+)?uses:[ \t]*['\"]?(?P<value>[^'\"\s#]+)", re.MULTILINE)
_TEMPLATE_PINNED_ACTION_RE = re.compile(
	r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}"
	r"|docker://[A-Za-z0-9._/:-]+@sha256:[0-9a-f]{64})\Z"
)


def test_wrapper_template_third_party_actions_are_sha_pinned() -> None:
	"""Consumers gate on full-SHA action refs (fun-token-multi-chain#640); the renderer keeps them as written."""
	unpinned = []
	for template_path in sorted(WORKFLOW_TEMPLATES_DIR.glob("*.yml")):
		for match in _TEMPLATE_USES_LINE_RE.finditer(template_path.read_text(encoding="utf-8")):
			value = match.group("value")
			if value.startswith(("./", "shubhodeep1/coding-workflows/.github/workflows/")):
				continue
			if not _TEMPLATE_PINNED_ACTION_RE.fullmatch(value):
				unpinned.append(f"{template_path.name}: {value}")
	assert not unpinned, (
		"third-party actions must be pinned to <owner>/<repo>@<40-hex SHA> "
		f"or docker://<image>@sha256:<64-hex>: {unpinned}"
	)
	# The docker:// branch has no template user yet; pin both sides of it.
	assert _TEMPLATE_PINNED_ACTION_RE.fullmatch("docker://ubuntu@sha256:" + "a" * 64)
	assert not _TEMPLATE_PINNED_ACTION_RE.fullmatch("docker://ubuntu@sha256:" + "a" * 63)
	assert not _TEMPLATE_PINNED_ACTION_RE.fullmatch("docker://ubuntu:latest")


_SUPPORT_TEMPLATE = """jobs:
  review:
    uses: shubhodeep1/coding-workflows/.github/workflows/review_autofix.yml@stable
  sweep:
    runs-on: ubuntu-latest
    steps:
      - name: Check out sweep support
        uses: actions/checkout@v5
        with:
          repository: shubhodeep1/coding-workflows
          ref: stable
          path: .security-hold-support
          persist-credentials: false
      - name: Check out outage support
        uses: actions/checkout@v5
        with:
          repository: shubhodeep1/coding-workflows
          ref: stable
          path: .provider-outage-support
      - name: Other repo
        uses: actions/checkout@v5
        with:
          repository: someone/else
          ref: stable
          path: .security-hold-support
      - name: Not a checkout
        uses: actions/setup-python@v5
        with:
          repository: shubhodeep1/coding-workflows
          ref: stable
          path: .security-hold-support
"""


def test_renderer_pins_security_hold_support_checkout_to_release_sha() -> None:
	"""Issue #7209: the sweep's support checkout runs the pinned release, never moving stable."""
	rendered_text = pin_reusable_workflow_refs(_SUPPORT_TEMPLATE, VALID_RELEASE_SHA.upper())
	expected = _SUPPORT_TEMPLATE.replace(
		"review_autofix.yml@stable", f"review_autofix.yml@{VALID_RELEASE_SHA} # stable"
	).replace(
		"          ref: stable\n          path: .security-hold-support\n          persist-credentials: false",
		f"          ref: {VALID_RELEASE_SHA} # stable\n          path: .security-hold-support\n          persist-credentials: false",
		1,
	).replace(
		"          ref: stable\n          path: .provider-outage-support\n",
		f"          ref: {VALID_RELEASE_SHA} # stable\n          path: .provider-outage-support\n",
		1,
	)
	assert rendered_text == expected
	# Other repositories and non-checkout steps keep `ref: stable`.
	assert rendered_text.count("ref: stable\n") == 2


def test_renderer_fails_closed_on_unpinnable_support_checkout() -> None:
	for broken in (
		_SUPPORT_TEMPLATE.replace("ref: stable\n          path: .security-hold-support\n          persist", "ref: main\n          path: .security-hold-support\n          persist", 1),
		_SUPPORT_TEMPLATE.replace("          ref: stable\n          path: .security-hold-support\n          persist", "          path: .security-hold-support\n          persist", 1),
	):
		try:
			pin_reusable_workflow_refs(broken, VALID_RELEASE_SHA)
		except ValueError as exc:
			assert ".security-hold-support" in str(exc)
		else:
			raise AssertionError("unpinnable support checkout was accepted")


def test_ai_review_template_pins_only_the_sweep_support_checkout() -> None:
	template_path = WORKFLOW_TEMPLATES_DIR / "ai-review.yml"
	template_text = template_path.read_text(encoding="utf-8")
	rendered_text = pin_reusable_workflow_refs(template_text, VALID_RELEASE_SHA)
	# Issue #10476: the non-retryable backfill is a reusable-workflow call now
	# (pinned through its `uses:` line), and issue #11899 folded the security
	# hold sweep into provider-outage-resume, so one support checkout is left.
	assert rendered_text.count(f"ref: {VALID_RELEASE_SHA} # stable") == 1
	assert f"/.github/workflows/workflow_failure_heal_non_retryable_backfill.yml@{VALID_RELEASE_SHA}" in rendered_text
	try:
		import yaml
	except ImportError:
		return
	jobs = yaml.safe_load(rendered_text)["jobs"]
	assert "security-hold-sweep" not in jobs
	# Issue #7291: the non-retryable backfill runs the pinned release too
	# (issue #10476: as a reusable workflow pinned by its `uses:` ref).
	assert jobs["non-retryable-backfill"]["uses"].endswith("@" + VALID_RELEASE_SHA)
	# tele-funtoken-msg-scoring#4566: the outage resume runs its helper with
	# GH_PAT, so it runs the pinned release as well; no support checkout is
	# left on the moving tag.
	assert jobs["provider-outage-resume"]["steps"][0]["with"]["ref"] == VALID_RELEASE_SHA
	assert "ref: stable\n" not in rendered_text


def test_other_templates_render_unchanged_by_support_pin() -> None:
	for template_path in sorted(WORKFLOW_TEMPLATES_DIR.glob("*.yml")):
		if template_path.name == "ai-review.yml":
			continue
		template_text = template_path.read_text(encoding="utf-8")
		uses_only = re.sub(
			r"(uses:[ \t]+shubhodeep1/coding-workflows/\.github/workflows/[A-Za-z0-9_.-]+\.yml)@stable\b(?:[ \t]+#[^\r\n]*)?$",
			rf"\1@{VALID_RELEASE_SHA} # stable",
			template_text,
			flags=re.MULTILINE,
		)
		assert pin_reusable_workflow_refs(template_text, VALID_RELEASE_SHA) == uses_only, template_path.name


def test_seed_commands_require_immutable_wrapper_rendering() -> None:
	for command_path in SEED_COMMANDS:
		command_text = command_path.read_text(encoding="utf-8")
		assert "scripts/workflow_wrapper_refs.py" in command_text
		assert "40-character" in command_text
		assert "# stable" in command_text
		assert "git fetch --force --no-tags origin refs/tags/stable" in command_text
		assert "--depth=1" not in command_text
		assert "git rev-parse 'FETCH_HEAD^{commit}'" in command_text
		assert "origin/stable" not in command_text
		assert "ref=<UPSTREAM_SHA>" in command_text
		assert "refreshes an existing copy to the current release pin" in command_text


def _fetch_step_run() -> str:
	# Text slice rather than a YAML parse so this file keeps running without
	# PyYAML: the fetch step body ends where the next step begins.
	wf = _workflow_text()
	marker = "\n        id: fetch\n"
	assert wf.count(marker) == 1, "fetch step not found exactly once"
	start = wf.index(marker)
	end = wf.find("\n      - name:", start)
	assert end > start, "fetch step has no following step"
	return wf[start:end]


def test_fetch_step_keeps_gh_pat_out_of_clone_url() -> None:
	"""SEC-001: GH_PAT never lands in the upstream clone argv or .git/config."""
	assert "x-access-token:${GH_TOKEN}@" not in _workflow_text()
	run = _fetch_step_run()
	assert "credential.helper=${UPSTREAM_CRED_HELPER}" in run
	assert "credential.helper= " in run
	assert "upstream_git clone --depth 1 --no-checkout" in run
	assert '"https://github.com/${TEMPLATES_REPO}.git"' in run
	assert "@github.com" not in run
	assert 'upstream_git fetch --force --no-tags --depth 1 origin "${TEMPLATES_REF}"' in run
	assert 'upstream_git checkout --detach "${UPSTREAM_SHA}"' in run
	assert 'upstream_git sparse-checkout set "${TEMPLATES_DIR}" "${SCRIPTS_DIR}"' in run
	assert not re.search(r"(?m)^\s*git (?:clone|fetch|checkout|sparse-checkout)\b", run)


def test_upstream_ls_remote_calls_use_credential_helper() -> None:
	wf = _workflow_text()
	assert not re.search(r'(?m)^\s*(?:(?:if !|&&) )?(?:[A-Za-z_]+="\$\()?git -C [^\n]*ls-remote', wf)
	assert len(re.findall(r'upstream_git -C "\$\{[A-Z_]+\}" ls-remote --tags origin', wf)) == 3


def main() -> int:
	test_profile_manifests_match_contracts()
	test_install_profile_docs_and_agents_contracts()
	test_fail_fast_validation_precedes_any_copy_mutation()
	test_guardrail_reason_codes_and_outputs_are_declared()
	test_profile_selection_and_non_destructive_downgrade_contracts()
	test_self_updater_is_refreshed_existing_only_for_every_profile()
	test_release_payload_is_validated_but_current_stable_wins()
	test_failure_summary_contract_is_present()
	test_summary_run_bodies_have_no_double_escaped_backticks()
	with tempfile.TemporaryDirectory() as summary_tmp_dir:
		test_failure_summary_lines_write_literal_backticks(Path(summary_tmp_dir))
	test_success_path_contracts_are_preserved()
	test_wrapper_ref_renderer_contract()
	test_every_wrapper_template_renders_to_an_immutable_ref()
	test_wrapper_template_third_party_actions_are_sha_pinned()
	test_renderer_pins_security_hold_support_checkout_to_release_sha()
	test_renderer_fails_closed_on_unpinnable_support_checkout()
	test_ai_review_template_pins_only_the_sweep_support_checkout()
	test_other_templates_render_unchanged_by_support_pin()
	test_seed_commands_require_immutable_wrapper_rendering()
	test_fetch_step_keeps_gh_pat_out_of_clone_url()
	test_upstream_ls_remote_calls_use_credential_helper()
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
