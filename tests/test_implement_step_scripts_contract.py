#!/usr/bin/env python3
"""Contract for implement.yml steps whose bodies live in scripts/ (#9678).

implement.yml reached 447,636 bytes, close to the 480,000-byte guard in
tests/test_workflow_file_size_limit.py. The run bodies of "Preflight
destructive-commit guard" and "Attempt post-Codex syntax repair" moved to
scripts/implement_step_*.sh. Each step keeps its name, id, if, env and
continue-on-error in the workflow. Its run: block sources the script only from
the trusted pre-editor copy in IMPLEMENT_STAGED_SUPPORT_RUN_DIR and fails
closed when that copy is missing or a symlink. Both steps run after the
isolated editor's writes are copied back, so a workspace copy must never run.
These checks pin that shape.

implement.yml then reached 404,795 bytes against the 430,000-byte contract
ceiling, so the run body of the editor step "Run Codex implementation" moved to
scripts/implement_step_run_codex_implementation.sh with the same wrapper
(#10409). The editor step sources its body from the trusted copy before the
editor writes anything, so the "runs after the editor step" check skips it.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import (  # noqa: E402
	IMPLEMENT_STEP_SCRIPTS,
	IMPLEMENT_WORKFLOW_PATH,
	REPO_ROOT,
	expanded_implement_text,
)

SCRIPTS_DIR = REPO_ROOT / "scripts"
STAGE_HELPER = SCRIPTS_DIR / "stage_support_for_phase.sh"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from ci_budget_watch import WORKFLOW_TEST_CEILING_BYTES  # noqa: E402

# One shared ceiling with the size watcher, so the two cannot drift (#10166).
MAX_WORKFLOW_BYTES = WORKFLOW_TEST_CEILING_BYTES
EDITOR_STEP = "Run Codex implementation"

STEP_METADATA: dict[str, dict] = {
	"Preflight destructive-commit guard": {
		"id": "preflight_destructive_guard",
		"if": "env.SKIP_IMPLEMENT != 'true'",
		"continue-on-error": None,
		"env": {
			"ALLOW_BULK_DELETE": "${{ vars.ALLOW_BULK_DELETE || 'false' }}",
			"BULK_DELETE_THRESHOLD": "${{ vars.BULK_DELETE_THRESHOLD || '3' }}",
			"BULK_DELETE_THRESHOLD_MD": "${{ vars.BULK_DELETE_THRESHOLD_MD || '100' }}",
			"ENFORCE_FILES_TOUCHED": "${{ vars.ENFORCE_FILES_TOUCHED || 'true' }}",
			"ALLOW_OUT_OF_SCOPE_FILES": "${{ vars.ALLOW_OUT_OF_SCOPE_FILES || 'false' }}",
			"ALLOW_WORKFLOW_EDITS": "${{ vars.ALLOW_WORKFLOW_EDITS || 'true' }}",
			"WRITE_GUARDS_ENABLED": "${{ vars.WRITE_GUARDS_ENABLED || 'true' }}",
			"SCOPE_LOCK_LABEL_ENABLED": "${{ vars.SCOPE_LOCK_LABEL_ENABLED || 'false' }}",
		},
	},
	"Attempt post-Codex syntax repair": {
		"id": "post_codex_syntax_repair",
		"if": "env.SKIP_IMPLEMENT != 'true' && env.HEAL_ROUTE != 'true' && steps.validate_syntax_changed_files.outcome == 'failure'",
		"continue-on-error": "true",
		"env": {
			"OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}",
			"DEPENDENCY_PROXY_ALLOWED_HOSTS": "${{ vars.DEPENDENCY_PROXY_ALLOWED_HOSTS || '' }}",
		},
	},
	"Run Codex implementation": {
		"id": "implement_run",
		"if": "env.SKIP_IMPLEMENT != 'true'",
		"continue-on-error": None,
		"env": {
			"OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}",
			"DEPENDENCY_PROXY_ALLOWED_HOSTS": "${{ vars.DEPENDENCY_PROXY_ALLOWED_HOSTS || '' }}",
			"TOOL_CALL_BUDGET": "${{ vars.TOOL_CALL_BUDGET_IMPLEMENT || '50' }}",
			"EDITOR_IDLE_TIMEOUT": "${{ vars.EDITOR_IDLE_TIMEOUT || '1200' }}",
			"EDITOR_MAX_WALL": "${{ vars.EDITOR_MAX_WALL || '7800' }}",
			"HEAL_ISOLATED_EDITOR_WALL_SECS": "${{ vars.HEAL_ISOLATED_EDITOR_WALL_SECS || '' }}",
			"WORKFLOW_HEAL_REPRODUCE_ENABLED": "${{ vars.WORKFLOW_HEAL_REPRODUCE_ENABLED || 'false' }}",
			"CODEX_HEARTBEAT_ENABLED": "${{ vars.CODEX_HEARTBEAT_ENABLED || '1' }}",
			"CODEX_HEARTBEAT_INTERVAL_SECS": "${{ vars.CODEX_HEARTBEAT_INTERVAL_SECS || '30' }}",
			"CODEX_STALL_GUARD_ENABLED": "${{ vars.CODEX_STALL_GUARD_ENABLED || 'false' }}",
			"CODEX_STALL_TIMEOUT_SECONDS": "${{ vars.CODEX_STALL_TIMEOUT_SECONDS || vars.EDITOR_IDLE_TIMEOUT || '600' }}",
			"CODEX_STALL_KILL_GRACE_SECONDS": "${{ vars.CODEX_STALL_KILL_GRACE_SECONDS || '30' }}",
			"TARGETED_FILE_CONTEXT_MAX_BYTES": "${{ vars.TARGETED_FILE_CONTEXT_MAX_BYTES || '102400' }}",
			"IMPLEMENT_PROMPT_CODEX_STDIN_CAP_CHARS": "${{ vars.IMPLEMENT_PROMPT_CODEX_STDIN_CAP_CHARS || '1048576' }}",
			"IMPLEMENT_PROMPT_MAX_BYTES": "${{ vars.IMPLEMENT_PROMPT_MAX_BYTES || '3200000' }}",
			"IMPLEMENT_ISOLATED_BASE_BRANCH": "${{ github.event.repository.default_branch }}",
			"CODEX_PROJECT_DOTFILE_WRITE_ENABLED": "${{ vars.CODEX_PROJECT_DOTFILE_WRITE_ENABLED || 'true' }}",
			"GH_TOKEN": "${{ secrets.GH_PAT }}",
			"AI_COMMENT_SIGNING_SECRET": "${{ secrets.AI_COMMENT_SIGNING_SECRET }}",
			"AI_COMMENT_JOB_TOKEN": "${{ github.token }}",
		},
	},
}


def _wrapper(script: str) -> str:
	return (
		f'IMPLEMENT_STEP_SCRIPT="${{IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}}/{script}"\n'
		'if [ -z "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-}" ] || [ ! -f "${IMPLEMENT_STEP_SCRIPT}" ] || [ -L "${IMPLEMENT_STEP_SCRIPT}" ]; then\n'
		f'  echo "::error::Trusted pre-editor copy of {script} is missing (IMPLEMENT_STAGED_SUPPORT_RUN_DIR=${{IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-<unset>}}); the step never runs a workspace copy."\n'
		"  exit 1\n"
		"fi\n"
		"# shellcheck source=/dev/null\n"
		'source "${IMPLEMENT_STEP_SCRIPT}"'
	)


def _raw() -> str:
	return IMPLEMENT_WORKFLOW_PATH.read_text(encoding="utf-8")


def _steps(text: str) -> list[dict]:
	"""Split the workflow into steps without a YAML dependency.

	Each step is {"name", "text", "run", "keys", "env"}; "run" is the dedented
	run: | body, "keys" maps the 8-space step keys to their scalar values.
	"""
	chunks = re.split(r"\n(?=      - name: )", text)[1:]
	steps = []
	for chunk in chunks:
		lines = chunk.split("\n")
		name = lines[0][len("      - name: "):].strip()
		if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"'":
			name = name[1:-1]
		keys: dict[str, str] = {}
		env: dict[str, str] = {}
		run_lines: list[str] = []
		idx = 1
		while idx < len(lines):
			line = lines[idx]
			key_match = re.match(r"^        ([a-z-]+):(?: (.*))?$", line)
			if line == "        run: |":
				for body in lines[idx + 1:]:
					if body and not body.startswith(" " * 10):
						break
					run_lines.append(body[10:])
				break
			if line == "        env:":
				idx += 1
				while idx < len(lines) and lines[idx].startswith(" " * 10):
					env_match = re.match(r"^          ([A-Z0-9_]+): (.*)$", lines[idx])
					if env_match:
						env[env_match.group(1)] = env_match.group(2)
					idx += 1
				continue
			if key_match:
				keys[key_match.group(1)] = (key_match.group(2) or "").strip()
			idx += 1
		while run_lines and run_lines[-1] == "":
			run_lines.pop()
		steps.append({"name": name, "text": chunk, "run": "\n".join(run_lines), "keys": keys, "env": env})
	return steps


def _step(steps: list[dict], name: str) -> dict:
	matches = [step for step in steps if step["name"] == name]
	assert len(matches) == 1, f"expected exactly one step named {name!r}, found {len(matches)}"
	return matches[0]


def _legacy_loop_names(text: str) -> list[str]:
	matches = re.findall(r"^\s*for f in (gh_helpers\.sh [^;]+); do$", text, re.M)
	assert matches, "Stage workflow support files no longer holds the `for f in gh_helpers.sh ...` loop"
	return matches[0].split()


def _helper_implement_required() -> list[str]:
	text = STAGE_HELPER.read_text(encoding="utf-8")
	block = re.search(r"^\timplement\)\n(.*?)^\t\t;;", text, re.M | re.S)
	assert block, "stage_support_for_phase.sh has no implement case"
	match = re.search(r"stage_support_required_scripts=\((.*?)\)", block.group(1), re.S)
	assert match, "implement case defines no stage_support_required_scripts"
	return match.group(1).split()


def test_workflow_keeps_fifty_thousand_bytes_of_headroom() -> None:
	size = IMPLEMENT_WORKFLOW_PATH.stat().st_size
	assert size <= MAX_WORKFLOW_BYTES, f"implement.yml is {size} bytes; move more run: bodies into scripts/ (#9678)"


def test_registry_wrappers_match_the_exact_text() -> None:
	steps = _steps(_raw())
	for name, script in IMPLEMENT_STEP_SCRIPTS.items():
		run = _step(steps, name)["run"]
		assert run == _wrapper(script), name
		assert ".codex-workflow-src" not in run, name
		assert '"scripts/' not in run and "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-scripts}" not in run, name
		assert (SCRIPTS_DIR / script).is_file(), script
	wrapped = set(re.findall(r'IMPLEMENT_STEP_SCRIPT="\$\{IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-\}/(implement_step_[a-z0-9_]+\.sh)"', _raw()))
	assert wrapped == set(IMPLEMENT_STEP_SCRIPTS.values())


def test_moved_steps_keep_id_if_env_and_continue_on_error() -> None:
	steps = _steps(_raw())
	for name, expected in STEP_METADATA.items():
		step = _step(steps, name)
		assert step["keys"].get("id") == expected["id"], name
		assert step["keys"].get("if") == expected["if"], name
		assert step["keys"].get("continue-on-error") == expected["continue-on-error"], name
		assert step["env"] == expected["env"], name
	preflight = _step(steps, "Preflight destructive-commit guard")["text"]
	assert "        # Step env overrides GITHUB_ENV so injected job values cannot weaken guards (#6504).\n        env:\n" in preflight


def test_scripts_have_header_mode_and_no_expressions() -> None:
	for name, script in IMPLEMENT_STEP_SCRIPTS.items():
		path = SCRIPTS_DIR / script
		text = path.read_text(encoding="utf-8")
		lines = text.split("\n")
		assert lines[0] == "#!/usr/bin/env bash", script
		assert lines[1] == "# shellcheck shell=bash", script
		assert lines[2].startswith("#") and f'"{name}"' in lines[2], script
		code_start = next(i for i, line in enumerate(lines) if not line.startswith("#"))
		assert any("#9678" in line for line in lines[:code_start]), script
		assert lines[code_start] == "set -euo pipefail", script
		assert "${{" not in text, script
		assert stat.S_IMODE(path.stat().st_mode) == 0o755, script
		assert text.endswith("\n") and not text.endswith("\n\n"), script


def test_preflight_marker_comments_are_unchanged() -> None:
	text = (SCRIPTS_DIR / IMPLEMENT_STEP_SCRIPTS["Preflight destructive-commit guard"]).read_text(encoding="utf-8")
	for marker in (
		"# >>> automation-path grant guard (preflight) >>>",
		"# <<< automation-path grant guard (preflight) <<<",
		"# >>> files_touched scope-enforcement guard (preflight) >>>",
		"# <<< files_touched scope-enforcement guard (preflight) <<<",
	):
		assert text.count(marker) == 1, marker


def test_scripts_are_staged_in_both_required_lists() -> None:
	legacy = _legacy_loop_names(_raw())
	helper = _helper_implement_required()
	for script in IMPLEMENT_STEP_SCRIPTS.values():
		assert script in legacy, script
		assert script in helper, script
	assert legacy == helper


def test_moved_steps_run_after_the_editor_step() -> None:
	names = [step["name"] for step in _steps(_raw())]
	editor = names.index(EDITOR_STEP)
	for name in IMPLEMENT_STEP_SCRIPTS:
		# The editor step sources its own body before the editor writes (#10409).
		if name != EDITOR_STEP:
			assert names.index(name) > editor, name


def test_expanded_text_inlines_the_bodies() -> None:
	expanded = expanded_implement_text()
	assert "IMPLEMENT_STEP_SCRIPT=" not in expanded
	assert 'source "${IMPLEMENT_STEP_SCRIPT}"' not in expanded
	for marker in (
		"# >>> automation-path grant guard (preflight) >>>",
		"# >>> files_touched scope-enforcement guard (preflight) >>>",
		'echo "repaired=false" >> "$GITHUB_OUTPUT"',
	):
		assert marker in expanded, marker
	steps = _steps(expanded)
	for name, script in IMPLEMENT_STEP_SCRIPTS.items():
		lines = (SCRIPTS_DIR / script).read_text(encoding="utf-8").rstrip("\n").split("\n")
		code = "\n".join(lines[next(i for i, line in enumerate(lines) if not line.startswith("#")):])
		assert _step(steps, name)["run"] == code, name


def test_expanded_bodies_parse_as_bash() -> None:
	if shutil.which("bash") is None:
		raise unittest.SkipTest("bash is not available")
	steps = _steps(expanded_implement_text())
	for name in IMPLEMENT_STEP_SCRIPTS:
		result = subprocess.run(["bash", "-n"], input=_step(steps, name)["run"], text=True, capture_output=True, check=False)
		assert result.returncode == 0, f"{name}: {result.stderr}"
	for script in IMPLEMENT_STEP_SCRIPTS.values():
		result = subprocess.run(["bash", "-n", str(SCRIPTS_DIR / script)], text=True, capture_output=True, check=False)
		assert result.returncode == 0, f"{script}: {result.stderr}"


def test_wrapper_fails_closed_without_the_trusted_copy() -> None:
	if shutil.which("bash") is None:
		raise unittest.SkipTest("bash is not available")
	import tempfile

	script = IMPLEMENT_STEP_SCRIPTS["Preflight destructive-commit guard"]
	wrapper = _wrapper(script)
	with tempfile.TemporaryDirectory() as tmp:
		base = Path(tmp)
		env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "IMPLEMENT_STAGED_SUPPORT_RUN_DIR")}
		unset = subprocess.run(["bash", "-c", wrapper], env=env, text=True, capture_output=True, check=False)
		assert unset.returncode == 1 and "IMPLEMENT_STAGED_SUPPORT_RUN_DIR=<unset>" in unset.stdout
		run_dir = base / "run"
		run_dir.mkdir()
		missing = subprocess.run(["bash", "-c", wrapper], env={**env, "IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(run_dir)}, text=True, capture_output=True, check=False)
		assert missing.returncode == 1 and "::error::Trusted pre-editor copy" in missing.stdout
		target = base / "evil.sh"
		target.write_text("echo ran-evil\n", encoding="utf-8")
		(run_dir / script).symlink_to(target)
		linked = subprocess.run(["bash", "-c", wrapper], env={**env, "IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(run_dir)}, text=True, capture_output=True, check=False)
		assert linked.returncode == 1 and "ran-evil" not in linked.stdout
		(run_dir / script).unlink()
		(run_dir / script).write_text("echo ran-trusted\n", encoding="utf-8")
		trusted = subprocess.run(["bash", "-c", wrapper], env={**env, "IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(run_dir)}, text=True, capture_output=True, check=False)
		assert trusted.returncode == 0 and "ran-trusted" in trusted.stdout


def test_editor_step_passes_the_dotfile_scope_only_to_this_step() -> None:
	"""#10863: the `.npmrc` write-back scope is exported before `prepare`, from the trusted copy."""
	script = (SCRIPTS_DIR / "implement_step_run_codex_implementation.sh").read_text(encoding="utf-8")
	export_at = script.index('export CODEX_ISOLATED_DOTFILE_SCOPE_FILE="${dotfile_scope_out}"')
	assert export_at < script.index('prepare --workdir "$(pwd)" --deps')
	assert script.index("unset CODEX_ISOLATED_DOTFILE_SCOPE_FILE") < export_at
	assert '"${IMPLEMENT_STAGED_SUPPORT_RUN_DIR}/files_touched_scope_guard.py"' in script
	assert '--allowlist-out "${dotfile_scope_out}"' in script
	assert '[ "${HEAL_ROUTE:-false}" != true ]' in script
	assert '"${CODEX_PROJECT_DOTFILE_WRITE_ENABLED:-true}" | tr \'[:upper:]\' \'[:lower:]\')" = "true" ]' in script
	for line in script.splitlines():
		if "GITHUB_ENV" in line:
			assert "DOTFILE" not in line
	# #11542: the scope also carries env templates, so either switch exports it.
	assert '|| [ "$(printf \'%s\' "${CODEX_ENV_TEMPLATE_WRITE_ENABLED:-true}" | tr \'[:upper:]\' \'[:lower:]\')" = "true" ]; }' in script
	for line in script.splitlines():
		if "GITHUB_ENV" in line:
			assert "ENV_TEMPLATE" not in line
	# The targeted-context prompt guard stays blanket for every `.env*` name.
	guard = script[script.index("  # BEGIN targeted-context credential guard"):script.index("  # END targeted-context credential guard")]
	assert 'lower.startswith(".env")' in guard



def test_targeted_context_drops_inlined_credential_dotfiles() -> None:
	"""#10863: a prompt block that inlined `.npmrc` (or another credential dotfile) is dropped."""
	import tempfile
	script = (SCRIPTS_DIR / "implement_step_run_codex_implementation.sh").read_text(encoding="utf-8")
	start = script.index("  # BEGIN targeted-context credential guard")
	end = script.index("  # END targeted-context credential guard")
	assert start < script.index("> \"${CODEX_PROMPT_FILE}\"")
	guard = script[start:end]
	cases = [
		("--- FILE: .npmrc (40 bytes) ---\n//r/:_authToken=abc123secret\n--- END FILE: .npmrc ---\n", True),
		("--- FILE: packages/web/.npmrc (10 bytes) ---\nx\n--- END FILE: packages/web/.npmrc ---\n", True),
		("--- FILE: .npmrc (not inlined) ---\n--- FILE: src/app.py (6 bytes) ---\nx = 1\n", False),
		("--- FILE: src/app.py (6 bytes) ---\nx = 1\n--- END FILE: src/app.py ---\n", False),
		("--- FILE: .npmrc (40 bytes \u2014 chunk-retrieved via semble) ---\n[1] .npmrc:1-1\n//r/:_authToken=abc123secret\n", True),
		("--- FILE: my dir/.npmrc (40 bytes) ---\n//r/:_authToken=abc123secret\n--- END FILE: my dir/.npmrc ---\n", True),
		("--- FILE: .env.local (12 bytes) ---\nTOKEN=abc123secret\n--- END FILE: .env.local ---\n", True),
		("--- FILE: src/app.py (900 bytes \u2014 chunk-retrieved via semble) ---\n[1] src/app.py:1-2\nx = 1\n\n"
			"[2] packages/web/.npmrc:1-1\n//r/:_authToken=abc123secret\n--- END FILE: src/app.py ---\n", True),
		("--- FILE: src/app.py (900 bytes \u2014 chunk-retrieved via semble) ---\nabc123secret\n--- END FILE: src/app.py ---\n", True),
		("--- FILE: src/app.py (900 bytes \u2014 chunk-retrieved via semble) ---\n[1] src/app.py:1-2\nx = 1\n\n"
			"[2] src/lib.py:3-4\ny = 2\n--- END FILE: src/app.py ---\n", False),
		("--- FILE: .config/gh/hosts.yml (30 bytes) ---\noauth_token: abc123secret\n", True),
		("--- FILE: config/secrets.json (30 bytes) ---\n{\"k\": \"abc123secret\"}\n", True),
		("--- FILE: deploy/app_credentials.yaml (30 bytes) ---\nk: abc123secret\n", True),
		("--- FILE: src/app.py (900 bytes \u2014 chunk-retrieved via semble) ---\n[1] src/app.py:1-2\n"
			"--- END FILE: src/app.py ---\n\n[2] packages/web/.npmrc:1-1\n//r/:_authToken=abc123secret\n"
			"--- END FILE: src/app.py ---\n", True),
		("--- FILE: src/app.py (900 bytes \u2014 chunk-retrieved via semble) ---\n[1] src/app.py:1-2\n"
			"--- FILE: x.py (3 bytes) ---\n\n[2] .env.local:1-1\nTOKEN=abc123secret\n--- END FILE: src/app.py ---\n", True),
		("--- FILE: src/secret_sauce.py (6 bytes) ---\nx = 1\n--- END FILE: src/secret_sauce.py ---\n", False),
		("--- FILE: .codex-workflow-src/scripts/x.py (6 bytes) ---\nx = 1\n", True),
	]
	with tempfile.TemporaryDirectory() as tmp:
		for text, dropped in cases:
			context = Path(tmp) / "ctx.txt"
			context.write_text(text, encoding="utf-8")
			proc = subprocess.run(
				["bash", "-c", guard],
				env={**os.environ, "TARGETED_FILES_CONTEXT_FILE": str(context)},
				capture_output=True, text=True, check=True,
			)
			if dropped:
				assert context.read_text(encoding="utf-8") == "", text
				assert "targeted_context_dropped reason=credential_dotfile" in proc.stdout
				assert "abc123secret" not in proc.stdout + proc.stderr
			else:
				assert context.read_text(encoding="utf-8") == text, text


# --- IMPLEMENT_RUN_RESULT exit line (#12069) ---------------------------------

RUN_SCRIPT = "implement_step_run_codex_implementation.sh"
RUN_RESULT_FORMAT = (
	"IMPLEMENT_RUN_RESULT outcome=%s stage=%s reason=%s attempts=%s engine=%s exit_code=%s"
)
RUN_RESULT_LINE_RE = re.compile(
	r"^IMPLEMENT_RUN_RESULT outcome=(success|failure) stage=(pre_engine|engine|post_engine) "
	r"reason=([a-z0-9_]{1,64}) attempts=([0-9]+) engine=([a-z0-9_-]{1,64}) exit_code=([0-9]+)$"
)
# (reason token, distinctive `::error::` text, number of sites)
RUN_RESULT_ERROR_SITES = [
	("support_missing", "::error::Missing required support script ${WATCHDOG_HELPERS}", 1),
	("support_missing", "::error::Missing required support script ${CODEX_STALL_GUARD_HELPER}", 1),
	("prompt_too_large", "over IMPLEMENT_PROMPT_MAX_BYTES (${IMPLEMENT_PROMPT_MAX_BYTES}); no engine call is made", 1),
	("isolation_support_missing", "::error::CODEX_ISOLATION trusted support copy missing", 1),
	("isolation_prepare_failed", "::error::CODEX_ISOLATION sandbox preparation failed", 1),
	("blocked", 'attempt ${attempt}: $(_gh_actions_escape "${codex_blocked_reason}")', 2),
	("blocked", "returned a deliberate BLOCKED verdict on attempt", 1),
	("budget_exhausted", "::error::Insufficient remaining budget", 1),
	("prompt_too_long_resumed", "the context overflowed in a resumed session on the last attempt", 1),
	("prompt_too_long", "the prompt is too long for the model (tokens=", 1),
	("request_user_input", "emitted request_user_input in exec mode", 1),
	("empty_output_streak", "produced no actionable output ${empty_streak} attempts in a row", 1),
	("diagnosed_failure", '::error::${diag_reason}.', 1),
]


def _run_script_text() -> str:
	return (SCRIPTS_DIR / RUN_SCRIPT).read_text(encoding="utf-8")


def _run_result_block() -> str:
	text = _run_script_text()
	start = text.index("# >>> IMPLEMENT_RUN_RESULT (#12069)")
	end = text.index("# <<< IMPLEMENT_RUN_RESULT")
	return text[start:end]


def _run_result_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("IMPLEMENT_RUN_RESULT")]


def _clean_env() -> dict[str, str]:
	drop = ("BASH_ENV", "ENV", "IMPLEMENT_STAGED_SUPPORT_RUN_DIR", "attempt", "implement_engine_name")
	return {key: value for key, value in os.environ.items() if key not in drop}


def test_run_result_line_on_real_support_missing_exit() -> None:
	if shutil.which("bash") is None:
		raise unittest.SkipTest("bash is not available")
	import tempfile

	with tempfile.TemporaryDirectory() as tmp:
		run_dir = Path(tmp) / "run"
		run_dir.mkdir()
		shutil.copy2(SCRIPTS_DIR / RUN_SCRIPT, run_dir / RUN_SCRIPT)
		proc = subprocess.run(
			["bash", "-c", _wrapper(RUN_SCRIPT)],
			env={**_clean_env(), "IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(run_dir)},
			text=True, capture_output=True, check=False, cwd=tmp,
		)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert f"::error::Missing required support script {run_dir}/watchdog_helpers.sh" in proc.stdout
	assert _run_result_lines(proc.stdout) == [
		"IMPLEMENT_RUN_RESULT outcome=failure stage=pre_engine reason=support_missing attempts=0 engine=unknown exit_code=1"
	]


def test_run_result_trap_harness_preserves_exit_code() -> None:
	if shutil.which("bash") is None:
		raise unittest.SkipTest("bash is not available")
	block = _run_result_block()
	cases = [
		# (prelude before the block, body after it, expected rc, expected reason, extra stdout)
		("", "true", 0, "none", None),
		("", "false", 1, "unclassified", None),
		("", "implement_run_result_reason=blocked; exit 7", 7, "blocked", None),
		("trap 'echo prev-ran rc=$?' EXIT", "implement_run_result_reason=budget_exhausted; exit 3", 3, "budget_exhausted", "prev-ran rc=3"),
		("trap 'echo prev-ran rc=$?' EXIT", "true", 0, "none", "prev-ran rc=0"),
		("", "trap 'echo helper-ran' EXIT; _implement_run_result_install_trap; exit 4", 4, "unclassified", "helper-ran"),
		("", "_implement_run_result_install_trap; _implement_run_result_install_trap; exit 5", 5, "unclassified", None),
		("", "implement_engine_name='Co/dex $(touch pwned) ::x'; attempt='2; rm'; implement_run_result_reason='Bad Reason::'; "
			"implement_run_result_stage=engine; exit 2", 2, "unclassified", None),
		("", "implement_engine_name=Claude; attempt=3; implement_run_result_stage=post_engine; (exit 0); x=$(echo sub); exit 9", 9, "unclassified", None),
	]
	import tempfile

	for prelude, body, rc, reason, extra in cases:
		script = f"set -euo pipefail\n{prelude}\n{block}\n{body}\n"
		with tempfile.TemporaryDirectory() as tmp:
			proc = subprocess.run(["bash", "-c", script], env=_clean_env(), text=True, capture_output=True, check=False, cwd=tmp)
			assert not (Path(tmp) / "pwned").exists(), body
		assert proc.returncode == rc, (body, proc.returncode, proc.stdout, proc.stderr)
		lines = _run_result_lines(proc.stdout)
		assert len(lines) == 1, (body, proc.stdout)
		match = RUN_RESULT_LINE_RE.match(lines[0])
		assert match, lines[0]
		assert match.group(1) == ("success" if rc == 0 else "failure"), lines[0]
		assert match.group(3) == reason, lines[0]
		assert match.group(6) == str(rc), lines[0]
		if extra is not None:
			assert extra in proc.stdout.splitlines(), (body, proc.stdout)
			assert proc.stdout.index(lines[0]) < proc.stdout.index(extra), proc.stdout
	hostile = subprocess.run(
		["bash", "-c", f"set -euo pipefail\n{block}\nimplement_engine_name='Co/dex $(x) ::x'; attempt='2; rm'; exit 2\n"],
		env=_clean_env(), text=True, capture_output=True, check=False,
	)
	assert _run_result_lines(hostile.stdout) == [
		"IMPLEMENT_RUN_RESULT outcome=failure stage=pre_engine reason=unclassified attempts=0 engine=codexxx exit_code=2"
	]
	claude = subprocess.run(
		["bash", "-c", f"set -euo pipefail\n{block}\nimplement_engine_name=Claude; attempt=3; implement_run_result_stage=post_engine\n"],
		env=_clean_env(), text=True, capture_output=True, check=False,
	)
	assert claude.returncode == 0
	assert _run_result_lines(claude.stdout) == [
		"IMPLEMENT_RUN_RESULT outcome=success stage=post_engine reason=none attempts=3 engine=claude exit_code=0"
	]


def test_run_result_reason_assigned_before_each_error_site() -> None:
	lines = _run_script_text().split("\n")
	for token, needle, count in RUN_RESULT_ERROR_SITES:
		sites = [i for i, line in enumerate(lines) if needle in line and "::error::" in line]
		assert len(sites) == count, (needle, sites)
		for site in sites:
			prev = site - 1
			while prev >= 0 and (not lines[prev].strip() or lines[prev].lstrip().startswith("#")):
				prev -= 1
			previous = lines[prev].strip()
			if token == "diagnosed_failure":
				assert previous == (
					'if [ "${implement_run_result_reason}" = "unclassified" ]; then implement_run_result_reason="diagnosed_failure"; fi'
				), previous
			else:
				assert previous == f'implement_run_result_reason="{token}"', (needle, previous)


def test_run_result_trap_has_no_exit_and_exact_format() -> None:
	text = _run_script_text()
	block = _run_result_block()
	start = block.index("_implement_run_result_on_exit()\n{")
	end = block.index("\n}\n", start)
	body = block[start:end]
	code = "\n".join(line for line in body.split("\n") if not line.lstrip().startswith("#"))
	# No `exit` at all: `$?` for a chained trap is restored by
	# _implement_run_result_status, which lives outside the trap body.
	assert not re.search(r"(^|[\s;&|(])exit(\s|;|\)|$)", code), code
	assert not re.search(r"\breturn\b", code), code
	assert body.split("\n")[2].strip() == "local implement_run_result_rc=$?"
	assert f"printf '{RUN_RESULT_FORMAT}\\n'" in block
	assert '|| true' in body.split("printf", 1)[1].split("\n  if", 1)[0]
	assert 'implement_run_result_stage="engine"\n  if [ "${HEAL_ROUTE:-false}" = true ]; then' in text
	assert 'done\nif [ "${implement_run_result_stage}" = "engine" ]; then implement_run_result_stage="post_engine"; fi\n' in text
	# Installed once in the block and again right before the attempt loop.
	assert text.count("\n_implement_run_result_install_trap\n") == 1
	assert "  _implement_run_result_install_trap\n  implement_engine_name=\"$(implement_engine_display_name)\"\n\n  for attempt in" in text
	trap_lines = [line for line in text.split("\n") if re.search(r"^\s*trap\s+(?!-p\b).*\bEXIT\b", line)]
	assert trap_lines == ["  trap '_implement_run_result_on_exit' EXIT"], trap_lines
	# The sourced helpers set no EXIT trap at source time: the only one in
	# codex_thread_reuse.sh lives inside codex_thread_reuse_wrapper_main.
	for helper in ("gh_helpers.sh", "transcript_archive.sh", "watchdog_helpers.sh"):
		helper_text = (SCRIPTS_DIR / helper).read_text(encoding="utf-8")
		assert not re.search(r"^\s*trap\b.*\bEXIT\b", helper_text, re.M), helper
	reuse = (SCRIPTS_DIR / "codex_thread_reuse.sh").read_text(encoding="utf-8")
	reuse_lines = reuse.split("\n")
	for index, line in enumerate(reuse_lines):
		if re.search(r"^\s*trap\b.*\bEXIT\b", line):
			opener = next(
				reuse_lines[i] for i in range(index, -1, -1) if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*\(\)", reuse_lines[i])
			)
			assert opener.startswith("codex_thread_reuse_wrapper_main"), (index, opener)


def main() -> int:
	tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
	skipped = 0
	for test in tests:
		try:
			test()
		except unittest.SkipTest:
			skipped += 1
	print(f"{len(tests) - skipped} passed, {skipped} skipped")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
