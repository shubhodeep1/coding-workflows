#!/usr/bin/env python3
"""Codex-driven .ai/validate.yml discovery for consumer repositories.

This module is invoked by `scripts/validation_refresh_runner.py` once per
consumer repo per refresh cycle. It runs the existing
`prompts/mode-validate-discover.txt` prompt against the consumer's
checked-out tree via the OpenAI Codex CLI (`codex exec`), validates the
output against `scripts/templates/slot_manifest.schema.json`, and reports
a typed `DiscoveryResult` so the caller can decide whether to seed a new
`.ai/validate.yml` (missing-manifest path) or open a "discovery disagrees"
PR (existing-manifest path with a `type` mismatch).

The module is intentionally self-contained: it does not import the shell
runtime fallback (`validate_process.sh`) which performs the same task
inside each consumer's own CI. The shell path remains the last-resort
fallback when a consumer has no committed `.ai/validate.yml` and the
daily refresh runner has not yet opened a discovery PR.

The agent runs on the engine of role `VALIDATION_REFRESH` (Claude by default,
codex on `AI_ENGINE_VALIDATION_REFRESH=codex` or when Claude is unavailable):
the Claude path goes through `claude_run_selected` from the trusted engine
root (`CLAUDE_ENGINE_SUPPORT_DIR`); the codex path is the unchanged
`codex exec` command line. Both run in the credential-free isolated container.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


SUPPORTED_FAMILIES = (
	"python-mongo-flask",
	"python-mongo-repo-checks",
	"python-repo-checks",
	"node-hardhat-solidity",
	"node-runtime",
)

# Mirrors the inline validator in `scripts/validate_process.sh` so the
# refresh-runner discovery path applies the same surface checks as the
# in-consumer runtime fallback. Adding a key here MUST stay in sync with
# the `expected_key` regex in `validate_process.sh`; the schema file is
# the deeper contract enforced separately via jsonschema.
_EXPECTED_TOP_LEVEL_KEY_RE = re.compile(
	r"^(type|entry|port|health_check|services|env_overrides|custom_tests|skip_tests|slots):\s*",
	re.IGNORECASE,
)
_FENCED_BLOCK_RE = re.compile(r"```(?:yaml|yml)?\n(.*?)```", flags=re.DOTALL | re.IGNORECASE)

# Git author name of every commit the discovery runner pushes. The
# superseded-PR sweep only closes PRs whose commits all carry this name.
# (The commit email changed over time, so the sweep matches on the name.)
DISCOVERY_COMMIT_AUTHOR_NAME = "codex-bot"

# Title prefix of a seed PR (`build_pr_branch_name` + the runner's title).
SEED_PR_TITLE_PREFIX = "chore(validation): seed .ai/validate.yml"

# Upper bound on open PRs read per consumer by the superseded-PR sweep.
DISCOVERY_PR_LIST_LIMIT = 100

# Family override (#10742): codex may pick python-mongo-flask for a repo whose
# app cannot pass the flask family's GET health probe. When the consumer ships
# its own `scripts/run_validation_repo_checks.sh` (not the onboarding
# placeholder the seed PR writes from
# `examples/validation-fixtures/run_validation_repo_checks.sh`), discovery
# seeds python-mongo-repo-checks instead, drops `entry` (that family never
# reads it) and runs the repo's script as the only custom test.
REPO_CHECKS_SCRIPT_RELATIVE_PATH = "scripts/run_validation_repo_checks.sh"
REPO_CHECKS_SEED_CUSTOM_TESTS = ("bash scripts/run_validation_repo_checks.sh",)
# Text the onboarding placeholder prints; a file containing it (whatever its
# line endings or version) is still the placeholder, not the repo's own script.
REPO_CHECKS_PLACEHOLDER_MARKER = "validation onboarding placeholder:"
# Read cap for the placeholder-marker scan of the consumer's script.
REPO_CHECKS_SCRIPT_READ_CAP_BYTES = 1024 * 1024
FAMILY_OVERRIDE_FROM = "python-mongo-flask"
FAMILY_OVERRIDE_TO = "python-mongo-repo-checks"
# Same size limit validate_discovered_manifest_yaml applies.
DISCOVERY_MANIFEST_MAX_CHARS = 12000


def _wrapped_command_failure(exc: BaseException) -> bool:
	return (
		exc.__class__.__name__ == "CommandFailure"
		and hasattr(exc, "returncode")
		and hasattr(exc, "stderr")
	)


def _command_exception_returncode(exc: BaseException) -> int | None:
	value = getattr(exc, "returncode", None)
	return value if isinstance(value, int) else None


def _command_exception_stdout(exc: BaseException) -> str:
	stdout = getattr(exc, "stdout", None)
	if isinstance(stdout, str) and stdout:
		return stdout
	output = getattr(exc, "output", None)
	if isinstance(output, str):
		return output
	return ""


def _command_exception_stderr(exc: BaseException) -> str:
	stderr = getattr(exc, "stderr", None)
	return stderr if isinstance(stderr, str) else ""


def _command_exception_text(exc: BaseException) -> str:
	parts: list[str] = []
	for part in (_command_exception_stderr(exc), _command_exception_stdout(exc)):
		if part and part not in parts:
			parts.append(part)
	if not parts:
		parts.append(str(exc))
	return "\n".join(parts)


def _known_executor_failure(exc: BaseException) -> bool:
	return isinstance(
		exc,
		(subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError),
	) or _wrapped_command_failure(exc)


def _load_yaml_module() -> tuple[Any | None, str | None]:
	try:
		import yaml
	except ImportError as exc:
		return None, f"yaml_missing: {exc}"
	return yaml, None


@dataclass(frozen=True)
class DiscoveryResult:
	"""Outcome of running codex discovery against a consumer clone."""

	outcome: str  # one of: "success" | "failed"
	manifest_yaml: str | None = None
	parsed_manifest: dict[str, Any] | None = None
	attempts_used: int = 0
	failure_reason: str | None = None


@dataclass(frozen=True)
class DisagreementResult:
	"""Pairwise comparison of committed vs discovered manifests."""

	disagrees: bool
	committed_type: str | None
	discovered_type: str | None
	# Q7:A — only `type` field mismatch triggers a "discovery-disagrees" PR;
	# other granular differences (slots, optional keys) are intentionally
	# ignored to keep PR noise low.


@dataclass(frozen=True)
class OpenDiscoveryPr:
	"""One open discovery PR on a consumer repo, as `gh pr list` reports it."""

	number: int
	url: str
	head_branch: str
	title: str
	# True when every commit on the PR was written by the discovery runner
	# (author name `DISCOVERY_COMMIT_AUTHOR_NAME`); False when any commit was
	# not, so the PR may hold a person's edits and is never closed
	# automatically. None (the default, and what `list_open_discovery_prs`
	# sets) means the listing did not read commits (#11768: asking for them
	# there exceeds GitHub's GraphQL node limit); only the per-PR commit read
	# in `close_superseded_discovery_prs` then decides.
	bot_only: bool | None = None


@dataclass(frozen=True)
class DiscoverySupersedeOutcome:
	"""What the superseded-PR sweep did with one obsolete discovery PR."""

	number: int
	url: str
	head_branch: str
	reason: str  # superseded_by_newer_pr | manifest_already_committed | proposed_type_already_committed
	outcome: str  # closed | kept_human_commits | dry_run | close_failed
	detail: str | None = None


@dataclass(frozen=True)
class DiscoveryPrResult:
	"""Outcome of opening or reusing a discovery PR on the consumer repo."""

	pr_url: str | None
	pr_branch: str | None
	pr_was_reused: bool
	failure_reason: str | None  # populated when push/PR creation failed


class CommandExecutor:
	"""Thin subprocess wrapper used by tests to inject canned responses.

	Mirrors the shape of `validation_refresh_runner.CommandExecutor` so the
	refresh runner can pass through its own executor when wired in.
	"""

	def run(
		self,
		command: list[str],
		*,
		cwd: Path | None = None,
		check: bool = True,
		env_overrides: dict[str, str] | None = None,
		input_text: str | None = None,
		timeout: int = 600,
	) -> subprocess.CompletedProcess[str]:
		env = os.environ.copy()
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		if env_overrides:
			env.update(env_overrides)
		proc = subprocess.run(
			command,
			cwd=str(cwd) if cwd is not None else None,
			text=True,
			capture_output=True,
			check=False,
			env=env,
			input=input_text,
			timeout=timeout,
		)
		if check and proc.returncode != 0:
			raise subprocess.CalledProcessError(
				returncode=proc.returncode,
				cmd=command,
				output=proc.stdout,
				stderr=proc.stderr,
			)
		return proc


def _extract_yaml_candidate(raw_text: str) -> str:
	"""Strip fences/whitespace from codex stdout; matches validate_process.sh."""
	text = (raw_text or "").replace("\r", "")
	candidate = text.strip()
	if "```" in text:
		match = _FENCED_BLOCK_RE.search(text)
		if match:
			candidate = match.group(1).strip()
	return candidate


def validate_discovered_manifest_yaml(
	yaml_text: str,
	*,
	schema_path: Path,
) -> tuple[bool, dict[str, Any] | None, str | None]:
	"""Validate a discovered YAML manifest end-to-end.

	Returns (ok, parsed_dict, failure_reason). On success, parsed_dict is
	the loaded manifest and failure_reason is None. The schema check uses
	jsonschema against `scripts/templates/slot_manifest.schema.json`.
	"""

	if not yaml_text or not yaml_text.strip():
		return False, None, "empty_output"

	if len(yaml_text) > DISCOVERY_MANIFEST_MAX_CHARS:
		return False, None, "output_too_large"

	stripped = yaml_text.lstrip()
	if stripped.startswith(("{", "[")):
		return False, None, "looks_like_json_not_yaml"

	non_blank_non_comment_lines = [
		line.lstrip()
		for line in yaml_text.splitlines()
		if line.strip() and not line.lstrip().startswith("#")
	]
	if not non_blank_non_comment_lines:
		return False, None, "no_yaml_content"

	first_line = non_blank_non_comment_lines[0].lower()
	if first_line.startswith(("error:", "fatal:", "traceback", "exception")):
		return False, None, "looks_like_error_output"

	if not any(_EXPECTED_TOP_LEVEL_KEY_RE.match(line) for line in non_blank_non_comment_lines):
		return False, None, "no_expected_top_level_key"

	yaml, yaml_error = _load_yaml_module()
	if yaml is None:
		return False, None, yaml_error

	try:
		parsed = yaml.safe_load(yaml_text)
	except yaml.YAMLError as exc:
		return False, None, f"yaml_parse_error: {exc}"

	if not isinstance(parsed, dict):
		return False, None, "yaml_root_not_mapping"

	manifest_type = parsed.get("type")
	if not isinstance(manifest_type, str) or manifest_type not in SUPPORTED_FAMILIES:
		return False, None, f"unsupported_type: {manifest_type!r}"

	try:
		import jsonschema  # imported lazily so the module loads in minimal envs
	except ImportError as exc:
		return False, None, f"jsonschema_missing: {exc}"

	try:
		schema = json.loads(schema_path.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError) as exc:
		return False, None, f"schema_unreadable: {exc}"

	try:
		jsonschema.validate(parsed, schema)
	except jsonschema.ValidationError as exc:
		return False, None, f"schema_violation: {exc.message}"

	return True, parsed, None


def consumer_ships_repo_checks_script(clone_dir: Path, stub_script_path: Path | None) -> bool:
	"""True when the clone holds its own `scripts/run_validation_repo_checks.sh`.

	The file is untrusted consumer content: it is never executed, symlinks and
	paths resolving outside the clone are refused, and at most
	`REPO_CHECKS_SCRIPT_READ_CAP_BYTES` are read. Fails open to False (the
	discovered family is kept) when the stub path is missing or unreadable, the
	file is missing / not a regular file, it is larger than the read cap, it is
	byte-identical to the stub, it contains the placeholder marker, or any
	OSError occurs.
	"""

	if stub_script_path is None:
		return False
	try:
		stub_bytes = stub_script_path.read_bytes()
		candidate = clone_dir / REPO_CHECKS_SCRIPT_RELATIVE_PATH
		if candidate.is_symlink() or not candidate.is_file():
			return False
		resolved = candidate.resolve()
		if not resolved.is_relative_to(clone_dir.resolve()):
			return False
		size = resolved.stat().st_size
		# A file past the read cap cannot be fully scanned for the marker;
		# keep the discovered family rather than guess.
		if size > REPO_CHECKS_SCRIPT_READ_CAP_BYTES:
			return False
		# O_NOFOLLOW closes the window between the symlink check above and
		# the open: a path swapped for a symlink meanwhile raises OSError.
		with os.fdopen(os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
			head = handle.read(REPO_CHECKS_SCRIPT_READ_CAP_BYTES)
		if size == len(stub_bytes) and head == stub_bytes:
			return False
		if REPO_CHECKS_PLACEHOLDER_MARKER.encode("utf-8") in head:
			return False
	except OSError:
		return False
	return True


def apply_repo_checks_family_override(candidate_yaml: str) -> str | None:
	"""Rewrite a python-mongo-flask candidate as python-mongo-repo-checks.

	Returns the new YAML text, or None when no override applies (candidate too
	large before or after the rewrite, unparseable, not a mapping, PyYAML
	unavailable, or `type` is not python-mongo-flask). Key order is kept; `entry` is dropped and
	`custom_tests` is set to `REPO_CHECKS_SEED_CUSTOM_TESTS` (inserted right
	after `type` when missing). Codex's YAML comments are replaced by one
	explanatory comment line.
	"""

	if not candidate_yaml or len(candidate_yaml) > DISCOVERY_MANIFEST_MAX_CHARS:
		return None
	yaml, _yaml_error = _load_yaml_module()
	if yaml is None:
		return None
	try:
		parsed = yaml.safe_load(candidate_yaml)
	except yaml.YAMLError:
		return None
	if not isinstance(parsed, dict) or parsed.get("type") != FAMILY_OVERRIDE_FROM:
		return None

	seed_custom_tests = list(REPO_CHECKS_SEED_CUSTOM_TESTS)
	had_custom_tests = "custom_tests" in parsed
	rewritten: dict[Any, Any] = {}
	for key, value in parsed.items():
		if key == "entry":
			continue
		if key == "type":
			rewritten["type"] = FAMILY_OVERRIDE_TO
			if not had_custom_tests:
				rewritten["custom_tests"] = seed_custom_tests
			continue
		if key == "custom_tests":
			rewritten["custom_tests"] = seed_custom_tests
			continue
		rewritten[key] = value
	try:
		body = yaml.safe_dump(rewritten, sort_keys=False, default_flow_style=False, allow_unicode=True)
	except yaml.YAMLError:
		return None
	header = (
		f"# type set to {FAMILY_OVERRIDE_TO} by discovery: the repository ships its own "
		f"{REPO_CHECKS_SCRIPT_RELATIVE_PATH} (codex proposed {FAMILY_OVERRIDE_FROM})\n"
	)
	# The rewrite can be longer than the input; past the validator's limit it
	# would fail as output_too_large, so keep the candidate unchanged instead.
	if len(header + body) > DISCOVERY_MANIFEST_MAX_CHARS:
		return None
	return header + body


# Trusted helper next to this module; never resolved from the clone.
CODEX_ISOLATED_EXEC = Path(__file__).resolve().parent / "codex_isolated_exec.sh"

# Engine role of the discovery agent (.github/ai/claude_engine.json).
DISCOVERY_ENGINE_ROLE = "VALIDATION_REFRESH"


def _claude_engine_support_root() -> Path:
	"""Trusted engine root staged by validation-refresh.yml (never the clone)."""
	configured = os.environ.get("CLAUDE_ENGINE_SUPPORT_DIR", "")
	if configured:
		return Path(configured)
	return Path(os.environ.get("RUNNER_TEMP", "") or "/tmp") / "claude-engine-support"


def _claude_engine_script() -> Path | None:
	script = _claude_engine_support_root() / "scripts" / "ai_engine.sh"
	if script.is_symlink() or not script.is_file():
		return None
	return script


def resolve_discovery_engine() -> str:
	"""`claude` or `codex` for the discovery role; any problem means codex."""
	script = _claude_engine_script()
	if script is None:
		print(f"AI_ENGINE_FALLBACK role={DISCOVERY_ENGINE_ROLE} reason=engine_support_missing", file=sys.stderr)
		return "codex"
	try:
		proc = subprocess.run(
			["bash", "-c", f'source "$0"; ai_engine_for_role {DISCOVERY_ENGINE_ROLE}', str(script)],
			text=True,
			capture_output=True,
			check=False,
			timeout=60,
		)
	except (OSError, subprocess.SubprocessError):
		return "codex"
	if proc.stderr:
		sys.stderr.write(proc.stderr)
	return "claude" if proc.returncode == 0 and proc.stdout.strip() == "claude" else "codex"


def discover_manifest_via_codex(
	*,
	clone_dir: Path,
	prompt_path: Path,
	schema_path: Path,
	model: str,
	reasoning_effort: str,
	attempts: int,
	executor: CommandExecutor | None = None,
	per_call_timeout_secs: int | None = None,
	retry_backoff_base_secs: float = 5.0,
	sleep_fn: Callable[[float], None] = time.sleep,
	engine_resolver: Callable[[], str] | None = None,
	stub_entry_script_source: Path | None = None,
	repository: str = "",
) -> DiscoveryResult:
	"""Invoke `codex exec` against a consumer clone and validate output.

	Retries up to `attempts` times on validator rejection, with exponential
	backoff between attempts (mirrors validate_process.sh). Returns the
	first valid YAML or a failure with the last attempt's reason.

	`per_call_timeout_secs` caps the wall-clock of each individual `codex
	exec` invocation. When None (default) the executor's own default timeout
	applies — preserving the standalone behaviour. The refresh runner passes
	an explicit value so its aggregate discovery budget can reason about a
	single repo's worst-case cost (`attempts * per_call_timeout_secs`).

	`stub_entry_script_source` is the onboarding placeholder this repo ships.
	When given and the clone holds its own repo-checks script (see
	`consumer_ships_repo_checks_script`), a python-mongo-flask candidate is
	rewritten as python-mongo-repo-checks before validation, and one
	`VALIDATION_DISCOVERY_FAMILY_OVERRIDE` line is printed on success. When
	None (default) the discovered family is never changed.
	"""

	if attempts < 1:
		raise ValueError("attempts must be >= 1")

	if not prompt_path.is_file():
		return DiscoveryResult(
			outcome="failed",
			attempts_used=0,
			failure_reason=f"prompt_missing: {prompt_path}",
		)

	executor = executor or CommandExecutor()
	prompt_text = prompt_path.read_text(encoding="utf-8")
	# Engine of role VALIDATION_REFRESH. On codex the executor command is the
	# unchanged `codex exec` line; on Claude the same command is the fallback
	# claude_run_selected runs when Claude is unavailable (exit 75).
	engine = (engine_resolver or resolve_discovery_engine)()
	# Computed once per repo; the clone does not change between attempts.
	ships_repo_checks = (
		consumer_ships_repo_checks_script(clone_dir, stub_entry_script_source)
		if stub_entry_script_source is not None
		else False
	)
	engine_script = _claude_engine_script() if engine == "claude" else None
	if engine_script is None:
		engine = "codex"

	last_failure: str | None = None
	for attempt in range(1, attempts + 1):
		# The agent reads a consumer repository (untrusted prose), so it runs
		# in the credential-free, network-isolated container
		# (scripts/codex_isolated_exec.sh, read-only snapshot of the clone):
		# it never holds GH_PAT, the OpenRouter key or the clone's .git.
		command = [
			"bash",
			str(CODEX_ISOLATED_EXEC),
			"run",
			"--mode",
			"read-only",
			"--reasoning",
			reasoning_effort,
			"--",
			"--ask-for-approval",
			"never",
			"-c",
			"model_verbosity=low",
			"-c",
			f"model_reasoning_effort={reasoning_effort}",
			"-c",
			"include_apply_patch_tool=true",
			"exec",
			"--skip-git-repo-check",
			"--model",
			model,
			"--sandbox",
			"danger-full-access",
		]
		claude_io_dir: Path | None = None
		claude_out_path: Path | None = None
		try:
			run_kwargs: dict[str, Any] = {
				"cwd": clone_dir,
				"check": False,
				"input_text": prompt_text,
				"env_overrides": {"CODEX_DISABLE_TELEMETRY": "1"},
			}
			if engine == "claude" and engine_script is not None:
				# Prompt and output live in a private directory outside the
				# clone; the Claude run is read-only (AI_ENGINE_READ_ONLY).
				claude_io_dir = Path(tempfile.mkdtemp(prefix="validation-discovery-engine-"))
				claude_prompt_path = claude_io_dir / "prompt.txt"
				claude_out_path = claude_io_dir / "output.txt"
				claude_prompt_path.write_text(prompt_text, encoding="utf-8")
				command = [
					"bash",
					"-c",
					'source "$0"; claude_run_selected "$@"',
					str(engine_script),
					DISCOVERY_ENGINE_ROLE,
					str(claude_prompt_path),
					str(claude_out_path),
					str(clone_dir),
					"--codex-stdio",
					"--",
					*command,
				]
				run_kwargs["input_text"] = None
				run_kwargs["env_overrides"] = {
					"CODEX_DISABLE_TELEMETRY": "1",
					"AI_ENGINE_MODEL_HINT": model,
					"AI_ENGINE_EFFORT_HINT": reasoning_effort,
					"AI_ENGINE_READ_ONLY": "true",
				}
			# Cap each codex attempt when the caller supplies a per-call
			# budget; when None, defer to the executor's own default timeout.
			if per_call_timeout_secs is not None:
				run_kwargs["timeout"] = per_call_timeout_secs
			try:
				proc = executor.run(command, **run_kwargs)
				if claude_out_path is not None:
					# Claude (or its codex fallback) writes the output file.
					try:
						proc.stdout = claude_out_path.read_text(encoding="utf-8", errors="replace")
					except OSError:
						proc.stdout = ""
			finally:
				if claude_io_dir is not None:
					shutil.rmtree(claude_io_dir, ignore_errors=True)
		except Exception as exc:
			if isinstance(exc, subprocess.TimeoutExpired) or (
				_wrapped_command_failure(exc) and _command_exception_returncode(exc) == 124
			):
				last_failure = "codex_timeout"
				proc = None
			elif isinstance(exc, FileNotFoundError) or (
				_wrapped_command_failure(exc) and _command_exception_returncode(exc) == 127
			):
				# Codex CLI not installed in this environment — surface clearly
				# so the workflow log explains the missing prerequisite without
				# tripping the validator-rejection retry path.
				return DiscoveryResult(
					outcome="failed",
					attempts_used=attempt,
					failure_reason="codex_cli_missing",
				)
			elif isinstance(exc, subprocess.CalledProcessError) or _wrapped_command_failure(exc):
				returncode = _command_exception_returncode(exc)
				if returncode is None:
					raise
				last_failure = f"codex_rc_nonzero(rc={returncode})"
				proc = None
			else:
				raise
		else:
			if proc.returncode != 0:
				last_failure = f"codex_rc_nonzero(rc={proc.returncode})"
			else:
				candidate = _extract_yaml_candidate(proc.stdout or "")
				# The override runs before validation: a flask candidate with a
				# command-style `entry` (e.g. "python app.py") fails the schema's
				# flask entry rule, and the override drops `entry`.
				overridden = False
				if ships_repo_checks:
					override_text = apply_repo_checks_family_override(candidate)
					if override_text is not None:
						candidate = override_text
						overridden = True
				ok, parsed, reason = validate_discovered_manifest_yaml(
					candidate, schema_path=schema_path
				)
				if ok:
					if overridden:
						print(
							"VALIDATION_DISCOVERY_FAMILY_OVERRIDE "
							f"repository={repository or 'unknown'} from={FAMILY_OVERRIDE_FROM} "
							f"to={FAMILY_OVERRIDE_TO} reason=repo_checks_script_present"
						)
					return DiscoveryResult(
						outcome="success",
						manifest_yaml=_stable_normalize_manifest_yaml(candidate),
						parsed_manifest=parsed,
						attempts_used=attempt,
						failure_reason=None,
					)
				last_failure = f"validator_rejected: {reason}"

		if attempt < attempts:
			sleep_fn(retry_backoff_base_secs * (2 ** (attempt - 1)))

	return DiscoveryResult(
		outcome="failed",
		attempts_used=attempts,
		failure_reason=last_failure or "unknown",
	)


def _stable_normalize_manifest_yaml(candidate: str) -> str:
	"""Trim trailing whitespace + ensure single trailing newline.

	We do NOT re-emit via PyYAML — that would reorder keys and lose the
	natural ordering codex emitted, hurting reviewer diff readability.
	"""

	cleaned = candidate.strip()
	return cleaned + "\n"


def classify_disagreement(
	committed_yaml_text: str | None,
	discovered_yaml_text: str,
) -> DisagreementResult:
	"""Return whether discovered manifest disagrees with committed manifest by `type`.

	Q7:A — only the top-level `type` field is considered. Optional-key
	differences (slots, custom_tests, etc.) do NOT trigger a PR.
	"""

	yaml, _yaml_error = _load_yaml_module()
	if yaml is None:
		return DisagreementResult(
			disagrees=False,
			committed_type=None,
			discovered_type=None,
		)

	discovered_type: str | None = None
	try:
		discovered_parsed = yaml.safe_load(discovered_yaml_text)
		if isinstance(discovered_parsed, dict):
			discovered_type_value = discovered_parsed.get("type")
			if isinstance(discovered_type_value, str):
				discovered_type = discovered_type_value
	except yaml.YAMLError:
		discovered_type = None

	committed_type: str | None = None
	if committed_yaml_text:
		try:
			committed_parsed = yaml.safe_load(committed_yaml_text)
			if isinstance(committed_parsed, dict):
				committed_type_value = committed_parsed.get("type")
				if isinstance(committed_type_value, str):
					committed_type = committed_type_value
		except yaml.YAMLError:
			committed_type = None

	if committed_type is None or discovered_type is None:
		# Treat unparseable / missing committed manifest as agree to avoid
		# spurious PRs when the committed YAML is malformed but present.
		# The missing-manifest path is handled by the caller before this
		# function is reached.
		return DisagreementResult(
			disagrees=False,
			committed_type=committed_type,
			discovered_type=discovered_type,
		)

	return DisagreementResult(
		disagrees=committed_type != discovered_type,
		committed_type=committed_type,
		discovered_type=discovered_type,
	)


_PR_BRANCH_LEAF_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PR_BRANCH_PREFIX_SLUG_RE = re.compile(r"[^A-Za-z0-9._/-]+")


def _slugify_for_branch_leaf(value: str) -> str:
	slug = _PR_BRANCH_LEAF_SLUG_RE.sub("-", value or "").strip("-")
	return slug or "discovery"


def _slugify_for_branch_prefix(value: str) -> str:
	slug = _PR_BRANCH_PREFIX_SLUG_RE.sub("-", value or "").strip("-/")
	return slug or "discovery"


def build_pr_branch_name(*, prefix: str, consumer_head_sha: str, discovered_type: str) -> str:
	"""Deterministic branch name keyed by head SHA + discovered type.

	Pinning the SHA into the branch name lets the idempotency check (Q8:A)
	cleanly skip when the committed HEAD has not moved since the last
	open PR — a new SHA implies a fresh discovery PR is in scope.
	"""

	short_sha = (consumer_head_sha or "")[:12].lower() or "unknown-sha"
	type_slug = _slugify_for_branch_leaf(discovered_type)
	prefix_slug = _slugify_for_branch_prefix(prefix)
	return f"{prefix_slug}/{short_sha}/{type_slug}"


def _find_existing_open_pr_url(
	*,
	consumer_slug: str,
	base_branch: str,
	pr_branch: str,
	executor: CommandExecutor,
	fail_open: bool = False,
) -> tuple[str | None, str | None]:
	try:
		existing = executor.run(
			[
				"gh",
				"pr",
				"list",
				"--repo",
				consumer_slug,
				"--base",
				base_branch,
				"--head",
				pr_branch,
				"--state",
				"open",
				"--json",
				"url,number",
			],
			check=True,
		)
	except Exception as exc:
		if not _known_executor_failure(exc):
			raise
		if fail_open:
			return None, None
		returncode = _command_exception_returncode(exc)
		error_text = (_command_exception_text(exc).strip() or str(exc))[:300]
		rc_text = "unknown" if returncode is None else str(returncode)
		return None, f"gh_pr_list_failed(rc={rc_text}): {error_text}"

	try:
		existing_payload = json.loads((existing.stdout or "").strip() or "[]")
	except json.JSONDecodeError:
		existing_payload = []

	if isinstance(existing_payload, list):
		for item in existing_payload:
			if not isinstance(item, dict):
				continue
			url = item.get("url")
			if isinstance(url, str) and url:
				return url, None
	return None, None


def open_or_update_discovery_pr(
	*,
	consumer_slug: str,
	consumer_clone_dir: Path,
	base_branch: str,
	pr_branch: str,
	manifest_yaml: str,
	entry_script_text: str | None,
	entry_script_relative_path: str,
	pr_title: str,
	rationale_md: str,
	label: str | None,
	executor: CommandExecutor | None = None,
) -> DiscoveryPrResult:
	"""Create or reuse a discovery PR for one consumer repo (Q2:A + Q8:A).

	Behaviour:
	- If an open PR already exists for `pr_branch` against `base_branch`,
		return reused=True without touching the branch (Q8:A).
	- Otherwise, push a new branch with the manifest (+ optional entry
		script) to the consumer repo and open a PR.
	- On `git push` failure (likely scope), return `failure_reason` set
		so the caller can record `outcome=push_denied` (Q9:A).
	"""

	executor = executor or CommandExecutor()

	# Q8:A — list any existing open PRs on this branch first; skip if found.
	existing_pr_url, lookup_error = _find_existing_open_pr_url(
		consumer_slug=consumer_slug,
		base_branch=base_branch,
		pr_branch=pr_branch,
		executor=executor,
	)
	if lookup_error:
		return DiscoveryPrResult(
			pr_url=None,
			pr_branch=pr_branch,
			pr_was_reused=False,
			failure_reason=lookup_error,
		)
	if existing_pr_url:
		return DiscoveryPrResult(
			pr_url=existing_pr_url,
			pr_branch=pr_branch,
			pr_was_reused=True,
			failure_reason=None,
		)

	# Stage the manifest + entry script into the consumer clone on a new branch.
	try:
		executor.run(
			["git", "checkout", "-B", pr_branch, f"origin/{base_branch}"],
			cwd=consumer_clone_dir,
			check=True,
		)
		clone_root = consumer_clone_dir.resolve()
		manifest_path = consumer_clone_dir / ".ai" / "validate.yml"
		manifest_path.parent.mkdir(parents=True, exist_ok=True)
		manifest_path.write_text(manifest_yaml, encoding="utf-8")

		if entry_script_text:
			entry_path = (consumer_clone_dir / entry_script_relative_path).resolve()
			if not entry_path.is_relative_to(clone_root):
				return DiscoveryPrResult(
					pr_url=None,
					pr_branch=pr_branch,
					pr_was_reused=False,
					failure_reason="git_stage_failed: invalid_entry_script_path",
				)
			entry_path.parent.mkdir(parents=True, exist_ok=True)
			if not entry_path.exists():
				entry_path.write_text(entry_script_text, encoding="utf-8")
				entry_path.chmod(entry_path.stat().st_mode | 0o111)

		executor.run(
			["git", "config", "user.name", DISCOVERY_COMMIT_AUTHOR_NAME],
			cwd=consumer_clone_dir,
			check=True,
		)
		executor.run(
			["git", "config", "user.email", "codex-bot@users.noreply.invalid"],
			cwd=consumer_clone_dir,
			check=True,
		)
		paths_to_add = [".ai/validate.yml"]
		if entry_script_text:
			paths_to_add.append(entry_script_relative_path)
		executor.run(
			["git", "add", *paths_to_add],
			cwd=consumer_clone_dir,
			check=True,
		)
		executor.run(
			["git", "commit", "-m", pr_title],
			cwd=consumer_clone_dir,
			check=True,
		)
	except Exception as exc:
		if not _known_executor_failure(exc):
			raise
		return DiscoveryPrResult(
			pr_url=None,
			pr_branch=pr_branch,
			pr_was_reused=False,
			failure_reason=f"git_stage_failed: {exc}",
		)

	# Push the branch — Q9:A treats push failure as a clean per-consumer skip.
	try:
		executor.run(
			["git", "push", "-u", "origin", pr_branch],
			cwd=consumer_clone_dir,
			check=True,
		)
	except Exception as exc:
		if not _known_executor_failure(exc):
			raise
		existing_pr_url, _ = _find_existing_open_pr_url(
			consumer_slug=consumer_slug,
			base_branch=base_branch,
			pr_branch=pr_branch,
			executor=executor,
			fail_open=True,
		)
		if existing_pr_url:
			return DiscoveryPrResult(
				pr_url=existing_pr_url,
				pr_branch=pr_branch,
				pr_was_reused=True,
				failure_reason=None,
			)
		return DiscoveryPrResult(
			pr_url=None,
			pr_branch=pr_branch,
			pr_was_reused=False,
			failure_reason=f"push_denied: {_command_exception_stderr(exc).strip()[:300]}",
		)

	# Create the PR. The label is optional — if creation succeeds but
	# label application fails (label doesn't exist on the consumer),
	# downgrade to a warning and keep the PR.
	pr_create_command = [
		"gh",
		"pr",
		"create",
		"--repo",
		consumer_slug,
		"--base",
		base_branch,
		"--head",
		pr_branch,
		"--title",
		pr_title,
		"--body",
		rationale_md,
	]
	if label:
		pr_create_command.extend(["--label", label])

	try:
		create_proc = executor.run(pr_create_command, check=True)
	except Exception as exc:
		if not _known_executor_failure(exc):
			raise
		# Common case: label doesn't exist on the consumer repo. Retry
		# without the --label argument before giving up.
		error_text = _command_exception_text(exc)
		if _is_missing_pr_label_error(error_text=error_text, label=label):
			fallback_command = pr_create_command[:-2]
			try:
				create_proc = executor.run(fallback_command, check=True)
			except Exception as inner_exc:
				if not _known_executor_failure(inner_exc):
					raise
				existing_pr_url, _ = _find_existing_open_pr_url(
					consumer_slug=consumer_slug,
					base_branch=base_branch,
					pr_branch=pr_branch,
					executor=executor,
					fail_open=True,
				)
				if existing_pr_url:
					return DiscoveryPrResult(
						pr_url=existing_pr_url,
						pr_branch=pr_branch,
						pr_was_reused=True,
						failure_reason=None,
					)
				return DiscoveryPrResult(
					pr_url=None,
					pr_branch=pr_branch,
					pr_was_reused=False,
					failure_reason=f"gh_pr_create_failed: {inner_exc}",
				)
		else:
			existing_pr_url, _ = _find_existing_open_pr_url(
				consumer_slug=consumer_slug,
				base_branch=base_branch,
				pr_branch=pr_branch,
				executor=executor,
				fail_open=True,
			)
			if existing_pr_url:
				return DiscoveryPrResult(
					pr_url=existing_pr_url,
					pr_branch=pr_branch,
					pr_was_reused=True,
					failure_reason=None,
				)
			return DiscoveryPrResult(
				pr_url=None,
				pr_branch=pr_branch,
				pr_was_reused=False,
				failure_reason=f"gh_pr_create_failed: {exc}",
			)

	pr_url = (create_proc.stdout or "").strip()
	if not pr_url.startswith("https://"):
		# `gh pr create` prints URL on stdout; if it didn't, treat as failure.
		return DiscoveryPrResult(
			pr_url=None,
			pr_branch=pr_branch,
			pr_was_reused=False,
			failure_reason="gh_pr_create_no_url",
		)

	return DiscoveryPrResult(
		pr_url=pr_url,
		pr_branch=pr_branch,
		pr_was_reused=False,
		failure_reason=None,
	)


def manifest_type_from_yaml(manifest_yaml_text: str | None) -> str | None:
	"""Return the top-level `type` of a `.ai/validate.yml` text, or None.

	None when the text is empty, unparseable, or PyYAML is unavailable.
	"""

	if not manifest_yaml_text:
		return None
	return classify_disagreement(
		committed_yaml_text=manifest_yaml_text,
		discovered_yaml_text="",
	).committed_type


def _is_bot_only_discovery_pr(commits: Any) -> bool:
	"""True when every commit on the PR has `DISCOVERY_COMMIT_AUTHOR_NAME` as author.

	Unknown or empty commit data counts as not bot-only, so a PR is only
	closed on positive evidence that no person committed to it.
	"""

	if not isinstance(commits, list) or not commits:
		return False
	for commit in commits:
		if not isinstance(commit, dict):
			return False
		authors = commit.get("authors")
		if not isinstance(authors, list) or not authors:
			return False
		for author in authors:
			if not isinstance(author, dict) or author.get("name") != DISCOVERY_COMMIT_AUTHOR_NAME:
				return False
	return True


def list_open_discovery_prs(
	*,
	consumer_slug: str,
	base_branch: str,
	pr_branch_prefix: str,
	executor: CommandExecutor | None = None,
) -> tuple[list[OpenDiscoveryPr], str | None]:
	"""List the open discovery PRs on one consumer repo.

	Input: the consumer slug, its default branch, and the discovery branch
	prefix. Output: `(prs, error)`; `prs` holds every open PR against
	`base_branch` whose head branch starts with `<prefix>/`, each with
	`bot_only=None` (commits not read), and `error` is set (with `prs`
	empty) when the lookup failed.

	API cost: one `gh pr list` call per consumer (§15), without `commits`.
	Asking for commits there nests PRs -> commits -> authors, and GitHub
	refuses that query for exceeding its 500,000-node limit whatever the
	real number of PRs (#11768). Commits are read instead only for the
	prefix-matched PRs `close_superseded_discovery_prs` picks to close, one
	`gh pr view --json commits` each. The caller passes the returned list on
	to `close_superseded_discovery_prs` for both of its uses in a cycle, so
	the sweep never lists twice. Fails open: a failed lookup returns an
	error string and the caller skips the sweep.
	"""

	executor = executor or CommandExecutor()
	try:
		proc = executor.run(
			[
				"gh",
				"pr",
				"list",
				"--repo",
				consumer_slug,
				"--base",
				base_branch,
				"--state",
				"open",
				"--limit",
				str(DISCOVERY_PR_LIST_LIMIT),
				"--json",
				"number,url,headRefName,title",
			],
			check=True,
		)
	except Exception as exc:
		if not _known_executor_failure(exc):
			raise
		returncode = _command_exception_returncode(exc)
		error_text = (_command_exception_text(exc).strip() or str(exc))[:300]
		rc_text = "unknown" if returncode is None else str(returncode)
		return [], f"gh_pr_list_failed(rc={rc_text}): {error_text}"

	try:
		payload = json.loads((proc.stdout or "").strip() or "[]")
	except json.JSONDecodeError:
		return [], "gh_pr_list_unparseable"
	if not isinstance(payload, list):
		return [], "gh_pr_list_unparseable"

	if len(payload) >= DISCOVERY_PR_LIST_LIMIT:
		# The limit applies before the prefix filter, so older discovery PRs
		# may be missing from this listing. Say so instead of missing them silently.
		print(
			"VALIDATION_DISCOVERY_SUPERSEDED "
			f"repository={consumer_slug} outcome=list_truncated limit={DISCOVERY_PR_LIST_LIMIT}"
		)

	branch_prefix = _slugify_for_branch_prefix(pr_branch_prefix) + "/"
	prs: list[OpenDiscoveryPr] = []
	for item in payload:
		if not isinstance(item, dict):
			continue
		number = item.get("number")
		url = item.get("url")
		head_branch = item.get("headRefName")
		if not isinstance(number, int) or not isinstance(url, str) or not isinstance(head_branch, str):
			continue
		if not head_branch.startswith(branch_prefix):
			continue
		title = item.get("title")
		prs.append(
			OpenDiscoveryPr(
				number=number,
				url=url,
				head_branch=head_branch,
				title=title if isinstance(title, str) else "",
				# Commits are not listed (GraphQL node limit, #11768); the
				# per-PR read in close_superseded_discovery_prs decides.
				bot_only=None,
			)
		)
	return prs, None


def _discovery_pr_type_slug(*, head_branch: str, pr_branch_prefix: str) -> str | None:
	"""Return the `<type>` leaf of `<prefix>/<sha>/<type>`, or None."""

	branch_prefix = _slugify_for_branch_prefix(pr_branch_prefix) + "/"
	if not head_branch.startswith(branch_prefix):
		return None
	parts = head_branch[len(branch_prefix):].split("/")
	if len(parts) != 2 or not parts[1]:
		return None
	return parts[1]


def close_superseded_discovery_prs(
	*,
	consumer_slug: str,
	base_branch: str,
	pr_branch_prefix: str,
	open_prs: list[OpenDiscoveryPr],
	committed_type: str | None,
	manifest_committed: bool,
	replacement_branch: str | None = None,
	replacement_url: str | None = None,
	dry_run: bool = False,
	executor: CommandExecutor | None = None,
) -> list[DiscoverySupersedeOutcome]:
	"""Close open discovery PRs that can no longer be merged usefully.

	A PR from `open_prs` is obsolete when:
	- `replacement_branch` is set and the PR is on another branch: a newer
		discovery PR replaces it (`superseded_by_newer_pr`);
	- the default branch already has `.ai/validate.yml` and the PR is a seed
		PR, which can only conflict now (`manifest_already_committed`);
	- the default branch's manifest already has the `type` the PR proposes
		(`proposed_type_already_committed`).

	An obsolete PR is closed with `gh pr close --comment` (its branch is
	kept). It is left open, as `kept_human_commits`, when any commit on it
	was not written by the runner or it has no readable commits (checked by
	one commit read right before the close; a PR already marked
	`bot_only=False` is kept without that read), and as `dry_run` in dry-run
	mode once the commit read proved it bot-only.

	API cost: one `gh pr view --json commits` read plus one `gh pr close`
	per PR to be closed (the caller passes the list from
	`list_open_discovery_prs`, which does not read commits). In dry-run mode
	the read happens but the close does not. Only prefix-matched, obsolete
	PRs reach the read. Fails open: a failed read or close is reported as
	`close_failed` and the sweep goes on.
	"""

	executor = executor or CommandExecutor()
	committed_type_slug = _slugify_for_branch_leaf(committed_type) if committed_type else None
	outcomes: list[DiscoverySupersedeOutcome] = []

	for pr in open_prs:
		if replacement_branch is not None:
			if pr.head_branch == replacement_branch:
				continue
			reason = "superseded_by_newer_pr"
			why = f"a newer discovery PR replaces this one: {replacement_url or replacement_branch}"
		elif manifest_committed and pr.title.startswith(SEED_PR_TITLE_PREFIX):
			reason = "manifest_already_committed"
			why = (
				f"`.ai/validate.yml` is already committed on `{base_branch}`, "
				"so this seed PR can only conflict now"
			)
		elif (
			manifest_committed
			and committed_type_slug is not None
			and _discovery_pr_type_slug(head_branch=pr.head_branch, pr_branch_prefix=pr_branch_prefix)
			== committed_type_slug
		):
			reason = "proposed_type_already_committed"
			why = (
				f"`.ai/validate.yml` on `{base_branch}` already has `type: {committed_type}`, "
				"the type this PR proposes"
			)
		else:
			continue

		# A caller that already proved a person committed keeps the PR
		# without an API call. None (not read) and True both go on to the
		# commit read below.
		if pr.bot_only is False:
			outcomes.append(
				DiscoverySupersedeOutcome(
					number=pr.number,
					url=pr.url,
					head_branch=pr.head_branch,
					reason=reason,
					outcome="kept_human_commits",
				)
			)
			continue

		# Read the commits right before closing. This one read serves both the
		# human-commit check (the listing no longer reads commits, #11768) and
		# the race check (the post-open pass runs after the discovery model,
		# and a person may have pushed since). It runs in dry-run mode too, so
		# a dry run reports what a real run would do. A failed or unparseable
		# read closes nothing; missing or empty commits count as not bot-only.
		recheck_detail: str | None = None
		try:
			view = executor.run(
				["gh", "pr", "view", str(pr.number), "--repo", consumer_slug, "--json", "commits"],
				check=True,
			)
			view_payload = json.loads((view.stdout or "").strip() or "{}")
			if not isinstance(view_payload, dict):
				recheck_detail = "recheck_unparseable"
		except json.JSONDecodeError:
			recheck_detail = "recheck_unparseable"
		except Exception as exc:
			if not _known_executor_failure(exc):
				raise
			recheck_detail = "recheck_failed: " + (_command_exception_text(exc).strip() or str(exc))[:280]
		if recheck_detail is not None:
			outcomes.append(
				DiscoverySupersedeOutcome(
					number=pr.number,
					url=pr.url,
					head_branch=pr.head_branch,
					reason=reason,
					outcome="close_failed",
					detail=recheck_detail,
				)
			)
			continue
		if not _is_bot_only_discovery_pr(view_payload.get("commits")):
			outcomes.append(
				DiscoverySupersedeOutcome(
					number=pr.number,
					url=pr.url,
					head_branch=pr.head_branch,
					reason=reason,
					outcome="kept_human_commits",
				)
			)
			continue
		if dry_run:
			outcomes.append(
				DiscoverySupersedeOutcome(
					number=pr.number,
					url=pr.url,
					head_branch=pr.head_branch,
					reason=reason,
					outcome="dry_run",
				)
			)
			continue

		comment = (
			"Closed by the validation discovery runner: "
			f"{why}.\n\n"
			"Only PRs that hold nothing but the runner's own commits are closed this "
			"way. The branch is kept, so the PR can be reopened if it is still needed.\n\n"
			f"<!-- validation-discovery-superseded:v1 reason={reason} -->"
		)
		try:
			executor.run(
				[
					"gh",
					"pr",
					"close",
					str(pr.number),
					"--repo",
					consumer_slug,
					"--comment",
					comment,
				],
				check=True,
			)
		except Exception as exc:
			if not _known_executor_failure(exc):
				raise
			outcomes.append(
				DiscoverySupersedeOutcome(
					number=pr.number,
					url=pr.url,
					head_branch=pr.head_branch,
					reason=reason,
					outcome="close_failed",
					detail=(_command_exception_text(exc).strip() or str(exc))[:300],
				)
			)
			continue
		outcomes.append(
			DiscoverySupersedeOutcome(
				number=pr.number,
				url=pr.url,
				head_branch=pr.head_branch,
				reason=reason,
				outcome="closed",
			)
		)
	return outcomes


def _is_missing_pr_label_error(*, error_text: str, label: str | None) -> bool:
	if not label:
		return False
	lowered = (error_text or "").lower()
	label_lower = label.lower()
	return label_lower in lowered and (
		"could not add label" in lowered
		or "could not resolve to a label" in lowered
		or re.search(rf"label ['\"]?{re.escape(label_lower)}['\"]?.*not found", lowered) is not None
	)


def build_pr_rationale_markdown(
	*,
	consumer_slug: str,
	committed_type: str | None,
	discovered_type: str,
	consumer_head_sha: str,
	codex_model: str,
	reasoning_effort: str,
	attempts_used: int,
	is_seed: bool,
) -> str:
	"""Compose a PR body that explains why discovery proposed this manifest.

	The body intentionally does NOT use `Fixes #N` / `Closes #N` /
	`Resolves #N` (§19) — discovery PRs are seeded/updated by automation
	and must not auto-close any GitHub issue when merged.
	"""

	head_label = "(missing)" if not committed_type else f"`{committed_type}`"
	header = (
		"## Validation manifest seeded by codex discovery"
		if is_seed
		else "## Validation manifest disagreement (type mismatch)"
	)
	body_lines = [
		header,
		"",
		"Automated discovery from the workflow-templates daily refresh runner.",
		"This PR proposes a `.ai/validate.yml` for the consumer repo based on a",
		f"codex inspection of `{consumer_slug}` at commit `{consumer_head_sha[:12]}`.",
		"",
		"### Detection",
		"",
		f"- Committed `type`: {head_label}",
		f"- Discovered `type`: `{discovered_type}`",
		f"- Codex model: `{codex_model}` (reasoning effort: `{reasoning_effort}`, attempts used: {attempts_used})",
		"",
		"### Reviewer checklist",
		"",
		"- Confirm the proposed `type` matches the actual runtime / test surface of this repo.",
		"- Adjust `slots`, `custom_tests`, `skip_tests`, or `env_overrides` as needed before merging.",
		"- If discovery picked the wrong family, edit the manifest and merge — do not delete the PR.",
		"  The 7-day dedup window will keep the runner from proposing the same thing again.",
		"",
		"_Refs: workflow-templates daily validation refresh runner. The runner closes",
		"this PR automatically when a newer discovery PR replaces it, or once the",
		"default branch already has a `.ai/validate.yml` that makes it obsolete. A PR",
		"with any commit not made by the runner is never closed automatically._",
	]
	return "\n".join(body_lines)


@dataclass
class DiscoveryRunContext:
	"""Bundles per-cycle resolved configuration for a discovery dispatch."""

	source_root: Path
	prompt_path: Path
	schema_path: Path
	stub_entry_script_source: Path
	codex_model: str
	codex_reasoning_effort: str
	codex_attempts: int
	pr_branch_prefix: str
	pr_label: str | None
	dedup_days: int
	enabled: bool
	dry_run: bool
	# Aggregate wall-clock budget (seconds) for the codex discovery phase
	# across all consumer repos in one refresh cycle. The runner stops
	# invoking codex once the remaining budget can no longer cover a single
	# repo's worst case and degrades the rest to drift-monitoring only.
	# Default mirrors VALIDATION_DISCOVERY_BUDGET_SECS in the workflow.
	discovery_budget_secs: int = 2100
	supported_families: tuple[str, ...] = field(default_factory=lambda: SUPPORTED_FAMILIES)
	# Close obsolete discovery PRs each cycle (VALIDATION_DISCOVERY_CLOSE_SUPERSEDED).
	# Default mirrors the workflow default.
	close_superseded: bool = True
