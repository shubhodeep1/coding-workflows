#!/usr/bin/env python3
"""Render validation harness templates from a slot manifest."""

from __future__ import annotations

import argparse
import ast
import json
import posixpath
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
	import yaml
except ImportError:  # pragma: no cover - exercised via runtime dependency checks
	yaml = None

try:
	from jsonschema import Draft202012Validator
	from jsonschema.exceptions import SchemaError
except ImportError:  # pragma: no cover - exercised via runtime dependency checks
	Draft202012Validator = None
	SchemaError = None

try:
	from jinja2 import Environment, FileSystemLoader, StrictUndefined
	from jinja2.exceptions import TemplateError
except ImportError:  # pragma: no cover - exercised via runtime dependency checks
	Environment = None
	FileSystemLoader = None
	StrictUndefined = None
	TemplateError = Exception


class RenderValidationTemplatesError(Exception):
	"""Base error class for manifest rendering failures."""


class DependencyError(RenderValidationTemplatesError):
	"""Raised when a required runtime dependency is missing."""


class ManifestLoadError(RenderValidationTemplatesError):
	"""Raised when manifest loading fails."""


class SchemaLoadError(RenderValidationTemplatesError):
	"""Raised when schema loading fails."""


class ManifestValidationError(RenderValidationTemplatesError):
	"""Raised when manifest validation fails."""


class ManifestSafetyError(RenderValidationTemplatesError):
	"""Raised when a manifest value is unsafe to interpolate into generated shell."""


class EnvOverridesNotRenderedError(RenderValidationTemplatesError):
	"""Raised when a family's templates would drop manifest env_overrides."""


class FamilyResolutionError(RenderValidationTemplatesError):
	"""Raised when manifest family routing fails."""


class TemplateCollectionError(RenderValidationTemplatesError):
	"""Raised when collecting templates fails."""


class TemplateRenderError(RenderValidationTemplatesError):
	"""Raised when rendering templates fails."""


class OutputWriteError(RenderValidationTemplatesError):
	"""Raised when output write operations fail."""


@dataclass(frozen=True)
class FamilySpec:
	"""Template family routing metadata."""

	name: str
	relative_dir: str


@dataclass(frozen=True)
class TemplateSpec:
	"""Template source and destination mapping."""

	template_rel_path: str
	output_rel_path: Path


@dataclass(frozen=True)
class RenderedFile:
	"""Rendered output payload."""

	output_rel_path: Path
	content: str


FAMILY_REGISTRY: dict[str, FamilySpec] = {
	"python-mongo-flask": FamilySpec(name="python-mongo-flask", relative_dir="python-mongo-flask"),
	"python-repo-checks": FamilySpec(name="python-repo-checks", relative_dir="python-repo-checks"),
	"node-hardhat-solidity": FamilySpec(name="node-hardhat-solidity", relative_dir="node-hardhat-solidity"),
	"node-runtime": FamilySpec(name="node-runtime", relative_dir="node-runtime"),
	"python-mongo-repo-checks": FamilySpec(name="python-mongo-repo-checks", relative_dir="python-mongo-repo-checks"),
}

RENDERED_OUTPUT_ALIASES: dict[str, dict[str, str]] = {
	"python-mongo-flask": {
		"tests/10_http_smoke.sh": "tests/11_http_smoke.sh",
	},
	"node-hardhat-solidity": {
		"tests/20_rpc_probe.sh": "tests/25_rpc_probe.sh",
	},
}

MAX_MANIFEST_BYTES = 2 * 1024 * 1024
# slots.project_name is interpolated into generated shell tests. This allowlist
# is enforced in the renderer itself, independent of the --schema a caller
# passes (validation-refresh supplies its own schema path), so a shell-active
# value such as "x$(cmd)" or "x`cmd`" is rejected before any template renders.
# Mirrors the pattern on slots.project_name in slot_manifest.schema.json.
PROJECT_NAME_MAX_LENGTH = 128
PROJECT_NAME_PATTERN = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9 ._/@+:-]*[A-Za-z0-9._/@+:-])?\Z")
PORT_STRING_PATTERN = re.compile(r"\A[0-9]{1,5}\Z")
# canary_tools entries are tool names joined into the inline
# CANARY_TOOLS="${CANARY_TOOLS:-...}" default; validation_lint.py and the
# validate_process.sh canary-scope preflight read that literal line, so the
# entries are restricted to a shell-inert charset instead of being re-quoted.
CANARY_TOOL_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\Z")
MAX_SCHEMA_BYTES = 2 * 1024 * 1024
# env_overrides keys are written unquoted as YAML mapping keys in the rendered
# docker-compose.test.yml, so the renderer enforces the same key pattern as
# slot_manifest.schema.json's propertyNames itself (callers may pass a looser
# --schema). Mirrors the project_name / canary_tools checks above.
ENV_OVERRIDE_KEY_PATTERN = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
ENV_OVERRIDES_COMPOSE_PATH = Path("docker-compose.test.yml")
# Families that render a validate.env (the host-side driver's env file, read
# line by line by validate_driver.sh load_env_file) must carry every override
# there too (issue #10774). The node families write it with backslash escaping;
# the families in VALIDATE_ENV_BYTE_EXACT_FAMILIES write it so load_env_file
# reads it back byte-exact (issue #10793).
ENV_OVERRIDES_VALIDATE_ENV_PATH = Path("validate.env")
# load_env_file strips one pair of outer quotes and never unescapes, so these
# families write override values through the validate_env_literal filter
# (single quotes, or double quotes when the value holds a single quote) and the
# renderer refuses values that form cannot carry (issue #10793).
VALIDATE_ENV_BYTE_EXACT_FAMILIES = frozenset({"python-mongo-repo-checks"})
# Overrides these families keep out of validate.env (the app container still
# gets them through docker-compose.test.yml): the driver must keep targeting
# the rendered `app` service, and keep the HOME the validation sandbox pinned
# (the Docker CLI falls back to HOME for its config and plugins). Mirrors the
# loop filter in python-mongo-repo-checks/validate.env.j2 (issue #10793).
VALIDATE_ENV_CONTAINER_ONLY_KEYS = frozenset({"APP_SERVICE", "HOME"})
# (alternate name, generated default) pairs where the generated default takes
# precedence in the driver / repo-check runner. For VALIDATE_ENV_BYTE_EXACT_FAMILIES
# the verifier refuses a validate.env that still carries the generated default
# when only the alternate name is overridden (issue #10793).
VALIDATE_ENV_ALTERNATE_NAME_DEFAULTS = (
	("HEALTH_TIMEOUT", "HEALTH_TIMEOUT_SECONDS"),
	("HEALTH_POLL_INTERVAL", "HEALTH_POLL_INTERVAL_SECONDS"),
	("CUSTOM_TESTS", "CUSTOM_TESTS_JSON"),
	("SKIP_TESTS", "SKIP_TESTS_JSON"),
)
# Overrides holding a JSON list the repo-check runner decodes and splits on
# newlines, like custom_tests / skip_tests (VALIDATE_ENV_LINE_BREAK_LIST_KEYS).
VALIDATE_ENV_JSON_LIST_OVERRIDE_KEYS = ("CUSTOM_TESTS_JSON", "SKIP_TESTS_JSON")
# (plain key, JSON key, manifest list key, joiner) for the generated plain
# CUSTOM_TESTS / SKIP_TESTS defaults in python-mongo-repo-checks/validate.env.j2.
# The joiners mirror validate.env.j2 and must stay identical to it. The runner
# reads the plain value only when the matching *_JSON value is empty, so the
# renderer refuses a list it cannot write byte-exact when the *_JSON override is
# "" and the plain key is not overridden (issue #10871).
VALIDATE_ENV_PLAIN_LIST_DEFAULTS = (
	("CUSTOM_TESTS", "CUSTOM_TESTS_JSON", "custom_tests", " && "),
	("SKIP_TESTS", "SKIP_TESTS_JSON", "skip_tests", " "),
)
ENV_FILE_ASSIGNMENT_PATTERN = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*)=(.*)\Z")
# validate_driver.sh load_env_file exports every validate.env key into the
# host-side driver (`export "${key}=${value}"` under `set -euo pipefail`). Keys
# that would replace the environment the validation sandbox chose for the driver
# (executable lookup, Docker endpoint, temp directory, shell start-up and loader
# hooks), the paths the driver runs instead of the preflight-checked
# validation/ files (COMPOSE_FILE, TEST_DIR, LOG_DIR, COMPOSE_LOG), the names
# load_env_file declares `local` (the export binds the local and is lost when
# the function returns), or names Bash keeps read-only (the export fails and the
# driver aborts before Compose starts) are refused for families that render
# validate.env. Families without a validate.env keep such overrides
# container-only and are unaffected. ENV is deliberately not listed: the
# non-interactive driver never reads it, and it is a common app variable name.
ENV_OVERRIDES_DRIVER_RESERVED_KEYS = frozenset(
	{
		"PATH",
		"DOCKER_HOST",
		"DOCKER_CONTEXT",
		"DOCKER_CONFIG",
		"TMPDIR",
		"COMPOSE_FILE",
		"TEST_DIR",
		"LOG_DIR",
		"COMPOSE_LOG",
		"BASH_ENV",
		"LD_PRELOAD",
		"LD_LIBRARY_PATH",
		"LD_AUDIT",
		"IFS",
		"env_path",
		"line",
		"key",
		"value",
		"lineno",
		"trimmed",
		"first",
		"last",
		"UID",
		"EUID",
		"PPID",
		"SHELLOPTS",
		"BASHOPTS",
		"BASH_VERSINFO",
		# The driver's own python3 calls and its host-side `git archive HEAD`
		# inherit the exported environment: these names change which code the
		# interpreter imports (sitecustomize, user-site .pth files) or which
		# repository and git helpers the snapshot reads, undoing the sandbox's
		# scrub and pins (validation_harness_sandbox.sh strips GIT_CONFIG_* and
		# pins GIT_CONFIG_GLOBAL / GIT_CONFIG_NOSYSTEM). PYTHONPATH is deliberately
		# not listed: the driver's non-isolated `python3 -c` / `python3 -` already
		# put the repository root (cwd) first on sys.path, so a PYTHONPATH override
		# adds no import path the repository does not already control, and it is a
		# common app setting (for example PYTHONPATH=/workspace/src).
		"PYTHONHOME",
		"PYTHONUSERBASE",
		"GIT_DIR",
		"GIT_WORK_TREE",
		"GIT_COMMON_DIR",
		"GIT_OBJECT_DIRECTORY",
		"GIT_ALTERNATE_OBJECT_DIRECTORIES",
		"GIT_EXEC_PATH",
	}
)
# Prefix form of the reserved set: GIT_CONFIG_COUNT / GIT_CONFIG_KEY_<n> /
# GIT_CONFIG_VALUE_<n> / GIT_CONFIG_PARAMETERS / GIT_CONFIG_GLOBAL /
# GIT_CONFIG_SYSTEM / GIT_CONFIG_NOSYSTEM, mirroring the sandbox's GIT_CONFIG_* scrub.
ENV_OVERRIDES_DRIVER_RESERVED_PREFIXES = ("GIT_CONFIG_",)
# python-mongo-flask resolves one listen port from these overrides (FLASK_RUN_PORT
# first, then APP_PORT) and interpolates it into the compose `ports:` mapping and
# the healthcheck `sh -c` string, so the renderer restricts them to port numbers
# itself, independent of the --schema a caller passes (issue #10774).
FLASK_PORT_OVERRIDE_KEYS = ("FLASK_RUN_PORT", "APP_PORT")
# python-mongo-repo-checks writes custom_tests / skip_tests into validate.env
# lines that do not escape line breaks, so an entry holding CR or LF would start
# a new validate.env assignment (for example PATH=...) that validate_driver.sh
# exports into the host-side driver. Such an entry never produced a working
# validate.env, so the renderer refuses it outright (issue #10774).
VALIDATE_ENV_LINE_BREAK_LIST_KEYS = ("custom_tests", "skip_tests")
VALIDATE_ENV_LINE_BREAK_FAMILIES = frozenset({"python-mongo-repo-checks"})
# The same family writes slots.mongo_db_name raw into the MONGO_URL line of
# validate.env (no escaping), so a CR/LF there would inject an assignment too.
# The line is left out when MONGO_URL is overridden (issue #10774).
VALIDATE_ENV_LINE_BREAK_SLOT_KEYS = (("mongo_db_name", "MONGO_URL"),)
# For type python-mongo-flask, `entry` becomes FLASK_APP and Dockerfile.app runs
# `python -m flask --app "${FLASK_APP}" run`, so it must be a Flask app target,
# not a shell command (issue #10742: `entry: "python app.py"` made the app
# container exit 2 with `Could not import 'python app'` on every run). Accepted:
# a dotted module path, or a relative `.py` path whose `/`-separated segments
# start with a letter, digit or underscore, optionally followed by `:name` or a
# factory call `:name(args)`. Both patterns are mirrored in the `allOf` if/then
# of slot_manifest.schema.json; the renderer enforces them independently of the
# --schema a caller passes.
FLASK_ENTRY_MAX_LENGTH = 256
# One factory-call argument: optional `name=` then a literal Flask's
# `ast.literal_eval` accepts: `True`, `False`, `None`, an integer or decimal
# (`1`, `-2`, `0.5`), or a single-quoted string (`'testing'`, `'dev,prod'`,
# `'dev-config'`, `'cfg/dev'`). Bare names and attributes such as `cfg.Dev`
# are rejected: Flask fails them with "Failed to parse arguments as literal
# values" at container start. Container literals (dict, list, tuple, set such
# as `create_app({'TESTING':True})`) are deliberately not accepted, although
# Flask would parse them: the scalar subset keeps this pattern and its schema
# mirror flat, and a rejected value fails safe at render time with the /entry
# error (pass a config name string instead). This regex is the limiting gate;
# the ast check below only confirms what it admits. Arguments are non-empty
# and comma-separated, so
# malformed calls such as `create_app(,)`, `create_app(=)` or `create_app(')`
# fail here too; `()` is allowed. No whitespace or double quote inside the
# quotes (FLASK_APP is double-quoted in Dockerfile.app; the schema's `not`
# pattern rejects any whitespace). Integers have no leading zero (`08` is a
# Python SyntaxError) and positional arguments come before keyword ones
# (`create_app(debug=True,'dev')` is a SyntaxError too). Python keywords as the
# attribute or keyword-argument name (`:class`, `create_app(class=True)`,
# `create_app(True=1)`) are rejected by FLASK_ENTRY_RESERVED_NAME_PATTERN, and
# the renderer then parses the target the way Flask's `find_app_by_string`
# does, so every accepted call is one Flask's `ast.parse` can read.
_FLASK_ENTRY_FACTORY_LITERAL = r"(?:True|False|None|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|'[A-Za-z0-9_.,/-]*')"
_FLASK_ENTRY_FACTORY_KWARG = r"[A-Za-z_][A-Za-z0-9_]*=" + _FLASK_ENTRY_FACTORY_LITERAL
_FLASK_ENTRY_FACTORY_ARGS = (
	r"(?:" + _FLASK_ENTRY_FACTORY_LITERAL + r"(?:," + _FLASK_ENTRY_FACTORY_LITERAL + r")*"
	r"(?:," + _FLASK_ENTRY_FACTORY_KWARG + r")*"
	r"|" + _FLASK_ENTRY_FACTORY_KWARG + r"(?:," + _FLASK_ENTRY_FACTORY_KWARG + r")*)"
)
FLASK_ENTRY_TARGET_PATTERN = re.compile(
	r"\A(?:[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
	r"|(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.py)"
	r"(?::[A-Za-z_][A-Za-z0-9_]*(?:\(" + _FLASK_ENTRY_FACTORY_ARGS + r"?\))?)?\Z"
)
# A bare interpreter / server word is a command, not an app target. Matches the
# whole value only, so `flaskr`, `flask_app.py` and `python_service.wsgi:app`
# stay valid; anything with whitespace already fails FLASK_ENTRY_TARGET_PATTERN.
FLASK_ENTRY_COMMAND_WORD_PATTERN = re.compile(r"\A(?:python[0-9.]*|flask|gunicorn)\Z")
# Python keywords (keyword.kwlist) used as the attribute name after `:` or as a
# factory keyword-argument name. `=` and `:` never occur inside the quoted
# argument charset, so this cannot hit a string literal; a positional `True` /
# `None` is followed by `,` or `)` and stays valid. Mirrored in the schema's
# `not` pattern.
FLASK_ENTRY_PYTHON_KEYWORDS = (
	"False|None|True|and|as|assert|async|await|break|class|continue|def|del|elif|else|except|"
	"finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|"
	"while|with|yield"
)
FLASK_ENTRY_RESERVED_NAME_PATTERN = re.compile(r"[:(,](?:" + FLASK_ENTRY_PYTHON_KEYWORDS + r")(?:[(=]|\Z)")
FLASK_ENTRY_FAMILY = "python-mongo-flask"


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Render validation harness templates from .ai/validate.yml")
	parser.add_argument(
		"--manifest",
		default=".ai/validate.yml",
		help="Path to slot manifest YAML (default: .ai/validate.yml)",
	)
	parser.add_argument(
		"--schema",
		default="scripts/templates/slot_manifest.schema.json",
		help="Path to manifest JSON schema",
	)
	parser.add_argument(
		"--templates-root",
		default="workflow-templates/validation-harness",
		help="Root directory containing validation harness templates",
	)
	parser.add_argument(
		"--output-root",
		default="validation",
		help="Output root where rendered files are written",
	)
	return parser


def _missing_dependency_error(package_name: str) -> DependencyError:
	return DependencyError(
		f"Missing dependency '{package_name}'. Install required packages with: "
		"pip install pyyaml jsonschema jinja2"
	)


def _normalize_newlines(content: str) -> str:
	normalized = content.replace("\r\n", "\n").replace("\r", "\n")
	if not normalized.endswith("\n"):
		normalized += "\n"
	return normalized


def _stable_value(value: Any) -> Any:
	if isinstance(value, dict):
		return {key: _stable_value(value[key]) for key in sorted(value.keys(), key=str)}
	if isinstance(value, list):
		return [_stable_value(item) for item in value]
	return value


def _json_pointer_from_path(path_parts: list[Any]) -> str:
	if not path_parts:
		return "$"
	segments: list[str] = []
	for segment in path_parts:
		escaped = str(segment).replace("~", "~0").replace("/", "~1")
		segments.append(escaped)
	return "/" + "/".join(segments)


def load_manifest(manifest_path: Path) -> dict[str, Any]:
	if yaml is None:
		raise _missing_dependency_error("PyYAML")
	if not manifest_path.exists():
		raise ManifestLoadError(f"Manifest file not found: {manifest_path}")
	try:
		manifest_size = manifest_path.stat().st_size
	except OSError as exc:
		raise ManifestLoadError(f"Unable to read manifest '{manifest_path}': {exc}") from exc
	if manifest_size > MAX_MANIFEST_BYTES:
		raise ManifestLoadError(
			f"Manifest file '{manifest_path}' is too large ({manifest_size} bytes > {MAX_MANIFEST_BYTES} bytes)"
		)
	try:
		manifest_raw = manifest_path.read_text(encoding="utf-8")
	except OSError as exc:
		raise ManifestLoadError(f"Unable to read manifest '{manifest_path}': {exc}") from exc

	try:
		manifest = yaml.safe_load(manifest_raw)
	except yaml.YAMLError as exc:
		location = ""
		mark = getattr(exc, "problem_mark", None)
		if mark is not None:
			location = f" at line {mark.line + 1}, column {mark.column + 1}"
		raise ManifestLoadError(f"Failed to parse manifest '{manifest_path}'{location}: {exc}") from exc

	if manifest is None:
		manifest = {}
	if not isinstance(manifest, dict):
		raise ManifestLoadError(
			f"Manifest root must be a mapping/object, got {type(manifest).__name__} in '{manifest_path}'"
		)
	return manifest


def load_schema(schema_path: Path) -> dict[str, Any]:
	if not schema_path.exists():
		raise SchemaLoadError(f"Schema file not found: {schema_path}")
	try:
		schema_size = schema_path.stat().st_size
	except OSError as exc:
		raise SchemaLoadError(f"Unable to read schema '{schema_path}': {exc}") from exc
	if schema_size > MAX_SCHEMA_BYTES:
		raise SchemaLoadError(
			f"Schema file '{schema_path}' is too large ({schema_size} bytes > {MAX_SCHEMA_BYTES} bytes)"
		)
	try:
		schema = json.loads(schema_path.read_text(encoding="utf-8"))
	except json.JSONDecodeError as exc:
		raise SchemaLoadError(
			f"Invalid schema JSON in '{schema_path}' at line {exc.lineno}, column {exc.colno}: {exc.msg}"
		) from exc
	except OSError as exc:
		raise SchemaLoadError(f"Unable to read schema '{schema_path}': {exc}") from exc

	if not isinstance(schema, dict):
		raise SchemaLoadError(f"Schema root must be a JSON object in '{schema_path}'")
	return schema


def validate_manifest(manifest: dict[str, Any], schema: dict[str, Any]) -> None:
	if Draft202012Validator is None or SchemaError is None:
		raise _missing_dependency_error("jsonschema")
	try:
		Draft202012Validator.check_schema(schema)
		validator = Draft202012Validator(schema)
	except SchemaError as exc:
		raise SchemaLoadError(f"Invalid schema definition: {exc}") from exc
	errors = sorted(
		validator.iter_errors(manifest),
		key=lambda err: [str(part) for part in err.absolute_path],
	)
	if not errors:
		return

	detail_lines: list[str] = []
	for error in errors[:10]:
		path_pointer = _json_pointer_from_path(list(error.absolute_path))
		detail_lines.append(f"{path_pointer}: {error.message}")
	if len(errors) > 10:
		detail_lines.append(f"... {len(errors) - 10} additional validation errors")

	formatted = "\n".join(f"- {line}" for line in detail_lines)
	raise ManifestValidationError(f"Manifest validation failed:\n{formatted}")


def shell_quote(value: Any) -> str:
	"""Jinja filter: quote a manifest value as a single literal shell word."""
	return shlex.quote(str(value))


def enforce_shell_safe_manifest(manifest: dict[str, Any]) -> None:
	"""Reject manifest values that are unsafe in generated shell, whatever the schema.

	Error messages name the offending JSON pointer only; the raw value is never
	echoed, because it is untrusted repository content.
	"""
	slots = manifest.get("slots")
	if not isinstance(slots, dict):
		raise ManifestSafetyError("Manifest safety check failed: /slots must be a mapping")
	project_name = slots.get("project_name")
	if not isinstance(project_name, str) or not project_name:
		raise ManifestSafetyError("Manifest safety check failed: /slots/project_name must be a non-empty string")
	if len(project_name) > PROJECT_NAME_MAX_LENGTH:
		raise ManifestSafetyError(
			f"Manifest safety check failed: /slots/project_name exceeds {PROJECT_NAME_MAX_LENGTH} characters"
		)
	if PROJECT_NAME_PATTERN.match(project_name) is None:
		raise ManifestSafetyError(
			"Manifest safety check failed: /slots/project_name contains shell-active characters "
			"(allowed: letters, digits, space and . _ / @ + : -, starting with a letter or digit)"
		)
	canary_tools = slots.get("canary_tools")
	if not isinstance(canary_tools, list) or not canary_tools:
		raise ManifestSafetyError("Manifest safety check failed: /slots/canary_tools must be a non-empty list")
	for index, tool in enumerate(canary_tools):
		if not isinstance(tool, str) or CANARY_TOOL_PATTERN.match(tool) is None:
			raise ManifestSafetyError(
				f"Manifest safety check failed: /slots/canary_tools/{index} must be a tool name "
				"(letters, digits and . _ + -)"
			)
	if "tap_plan" in slots:
		tap_plan = slots["tap_plan"]
		if isinstance(tap_plan, bool) or not isinstance(tap_plan, int) or tap_plan < 1:
			raise ManifestSafetyError("Manifest safety check failed: /slots/tap_plan must be an integer >= 1")
	if "port" in manifest:
		port = manifest["port"]
		if isinstance(port, bool):
			port_value = None
		elif isinstance(port, int):
			port_value = port
		elif isinstance(port, str) and PORT_STRING_PATTERN.match(port):
			port_value = int(port)
		else:
			port_value = None
		if port_value is None or not 1 <= port_value <= 65535:
			raise ManifestSafetyError("Manifest safety check failed: /port must be an integer between 1 and 65535")
	env_overrides = manifest.get("env_overrides")
	if env_overrides is not None:
		if not isinstance(env_overrides, dict):
			raise ManifestSafetyError("Manifest safety check failed: /env_overrides must be a mapping")
		for index, (key, value) in enumerate(env_overrides.items()):
			if not isinstance(key, str) or ENV_OVERRIDE_KEY_PATTERN.match(key) is None:
				# Key is untrusted and unvalidated here: name it by position only.
				raise ManifestSafetyError(
					f"Manifest safety check failed: /env_overrides key #{index} must be an environment "
					"variable name (letters, digits and _, not starting with a digit)"
				)
			if not isinstance(value, str):
				raise ManifestSafetyError(
					f"Manifest safety check failed: /env_overrides/{key} must be a string"
				)
			# The family templates escape only backslash, `"`, `$`, CR and LF, so any
			# other C0 control character, DEL, a C1 control (U+0080-U+009F, NEL
			# included), or a YAML Unicode line break (LSEP, PSEP) would land raw in
			# a double-quoted YAML scalar. Reject it here, naming the key only
			# (values may be secret).
			if any(
				(ord(char) < 0x20 and char not in "\t\r\n")
				or 0x7F <= ord(char) <= 0x9F
				or char in "\u2028\u2029"
				for char in value
			):
				raise ManifestSafetyError(
					f"Manifest safety check failed: /env_overrides/{key} contains control characters"
				)


def enforce_flask_port_overrides(manifest: dict[str, Any]) -> None:
	"""Reject python-mongo-flask port overrides that are not one valid port.

	Runs after enforce_shell_safe_manifest, so env_overrides is already known to
	be a mapping of strings. Error messages name keys only, never values.
	"""
	manifest_type = manifest.get("type")
	if not isinstance(manifest_type, str) or manifest_type.strip() != FLASK_ENTRY_FAMILY:
		return
	env_overrides = manifest.get("env_overrides")
	if not isinstance(env_overrides, dict):
		return
	present: dict[str, str] = {}
	for key in FLASK_PORT_OVERRIDE_KEYS:
		if key not in env_overrides:
			continue
		value = env_overrides[key]
		if (
			not isinstance(value, str)
			or PORT_STRING_PATTERN.match(value) is None
			or not 1 <= int(value) <= 65535
			# The compose template interpolates the override verbatim into `ports:`
			# and the healthcheck, so only the canonical spelling is accepted:
			# "08000" is refused instead of being compared or published as-is.
			or str(int(value)) != value
		):
			raise ManifestSafetyError(
				f"Manifest safety check failed: /env_overrides/{key} must be a port number between 1 and 65535 "
				"without leading zeros"
			)
		present[key] = value
	if len(set(present.values())) > 1:
		raise ManifestSafetyError(
			"Manifest safety check failed: /env_overrides/"
			+ " and /env_overrides/".join(FLASK_PORT_OVERRIDE_KEYS)
			+ f" must be equal when both are set for type {FLASK_ENTRY_FAMILY} (one listen port drives "
			"the published port, the healthcheck and APP_URL)"
		)


def enforce_validate_env_list_entries(manifest: dict[str, Any]) -> None:
	"""Reject CR/LF in custom_tests / skip_tests / slots.mongo_db_name for families that would split them.

	Runs regardless of env_overrides, so an injected validate.env assignment
	cannot bypass the reserved-key refusal. Error messages name the JSON pointer
	only, never the value.
	"""
	manifest_type = manifest.get("type")
	if not isinstance(manifest_type, str) or manifest_type.strip() not in VALIDATE_ENV_LINE_BREAK_FAMILIES:
		return
	env_overrides = manifest.get("env_overrides")
	for list_key in VALIDATE_ENV_LINE_BREAK_LIST_KEYS:
		# Refused even when CUSTOM_TESTS / SKIP_TESTS is overridden. validate.env then
		# leaves out the generated *_JSON default (issue #10793), but the compose
		# app environment still carries the manifest list, and a multi-line entry
		# never produced one working check; the refusal stays independent of
		# overrides.
		entries = manifest.get(list_key)
		if not isinstance(entries, list):
			continue
		for index, entry in enumerate(entries):
			if isinstance(entry, str) and ("\n" in entry or "\r" in entry):
				raise ManifestSafetyError(
					f"Manifest safety check failed: /{list_key}/{index} must not contain line breaks "
					f"for type {manifest_type.strip()} (it is written to one validate.env line)"
				)
	slots = manifest.get("slots")
	for slot_key, override_key in VALIDATE_ENV_LINE_BREAK_SLOT_KEYS:
		if isinstance(env_overrides, dict) and override_key in env_overrides:
			continue
		slot_value = slots.get(slot_key) if isinstance(slots, dict) else None
		if isinstance(slot_value, str) and ("\n" in slot_value or "\r" in slot_value):
			raise ManifestSafetyError(
				f"Manifest safety check failed: /slots/{slot_key} must not contain line breaks "
				f"for type {manifest_type.strip()} (it is written to one validate.env line)"
			)


def validate_env_literal(value: Any) -> str:
	"""Jinja filter: write a value so validate_driver.sh load_env_file reads it back byte-exact.

	load_env_file strips one matching pair of outer quotes and does no
	unescaping. Single quotes are used unless the value holds `'` or ends in
	`\\` (Compose's env_file parser reads `\\'` as an escaped quote even inside
	single quotes, so such a value would never close). The fallback is double
	quotes, which Compose interpolates and unescapes, so it is used only when the
	value holds no `"`, `\\` or `$`. CR / LF would split the line. Anything else
	raises ManifestSafetyError; the message never echoes the value.
	"""
	text = str(value)
	if "\n" in text or "\r" in text:
		raise ManifestSafetyError(
			"Manifest safety check failed: a validate.env value contains a line break"
		)
	if "'" not in text and not text.endswith("\\"):
		return f"'{text}'"
	if not any(char in text for char in ('"', "\\", "$")):
		return f'"{text}"'
	raise ManifestSafetyError(
		"Manifest safety check failed: a validate.env value cannot be written byte-exact "
		"(it holds a single quote together with a double quote, backslash or $, or ends in a backslash)"
	)


def validate_env_plain_default(value: Any) -> str:
	"""Jinja filter: write a generated plain CUSTOM_TESTS / SKIP_TESTS default byte-exact.

	The runner uses the plain default only when the matching *_JSON value is
	empty. A value validate_env_literal cannot carry is written as an empty
	literal (`''`) rather than an altered command. An empty CUSTOM_TESTS fails
	closed ("custom tests are configured"); an empty SKIP_TESTS skips nothing, so
	the real safeguard for both keys is enforce_validate_env_override_values,
	which refuses the render when that plain default would actually be used
	(issue #10871). The value is never echoed.
	"""
	try:
		return validate_env_literal(value)
	except ManifestSafetyError:
		return "''"


def compose_env_default(value: Any, var_name: str, quote: str = "single") -> str:
	"""Jinja filter: write a manifest value as a Compose `${VAR:-default}` YAML scalar (issue #11702).

	Returns the whole quoted YAML scalar. Compose interpolates every value,
	defaults included (they may nest `${...}`), so `$` is written as `$$` and the
	container sees the manifest text byte-exact instead of an empty `$name` or a
	host value. Compose has no escape for `}`: it ends `${VAR:-...}` at the first
	closing brace it counts, and a `$${` (an escaped `${`) is still counted as an
	opening one. A value holding `{` or `}` is therefore written as the escaped
	literal without the `${VAR:-...}` wrapper, so it is not cut short; only that
	value loses the host-variable override through Compose interpolation. The
	python-mongo-repo-checks runner still passes the host value with
	`docker compose exec -e`; the node-runtime runner reads the Compose
	`environment:` entry, so there a host or validate.env CUSTOM_TESTS_JSON /
	SKIP_TESTS_JSON no longer overrides a default that holds a brace.

	quote="single" writes a YAML single-quoted scalar (`'` doubled) and refuses
	CR / LF; quote="double" writes a YAML double-quoted scalar with `\\`, `"`,
	CR and LF escaped, like the env_overrides loops. Other control characters,
	which no YAML scalar here can carry raw, are refused in both modes. Errors
	never echo the value (it is untrusted repository content).
	"""
	if not isinstance(var_name, str) or ENV_OVERRIDE_KEY_PATTERN.match(var_name) is None:
		raise ManifestSafetyError(
			"Manifest safety check failed: compose_env_default needs an environment variable name"
		)
	if quote not in ("single", "double"):
		raise ManifestSafetyError(
			f"Manifest safety check failed: compose_env_default quote for {var_name} must be 'single' or 'double'"
		)
	text = str(value)
	if any(
		(ord(char) < 0x20 and char not in "\t\r\n")
		or 0x7F <= ord(char) <= 0x9F
		or char in "\u2028\u2029"
		for char in text
	):
		raise ManifestSafetyError(
			f"Manifest safety check failed: the {var_name} default contains control characters"
		)
	escaped = text.replace("$", "$$")
	if "{" in escaped or "}" in escaped:
		scalar = escaped
	else:
		scalar = "${" + var_name + ":-" + escaped + "}"
	if quote == "single":
		if "\n" in scalar or "\r" in scalar:
			raise ManifestSafetyError(
				f"Manifest safety check failed: the {var_name} default contains a line break"
			)
		return "'" + scalar.replace("'", "''") + "'"
	return (
		'"'
		+ scalar.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n")
		+ '"'
	)


def enforce_validate_env_override_values(manifest: dict[str, Any]) -> None:
	"""Refuse env_overrides values validate.env cannot carry byte-exact (issue #10793).

	Only for VALIDATE_ENV_BYTE_EXACT_FAMILIES; container-only keys are not
	written to validate.env and are skipped. Runs after enforce_shell_safe_manifest,
	so env_overrides is a mapping of strings. Names keys only, never values.
	"""
	manifest_type = manifest.get("type")
	if not isinstance(manifest_type, str) or manifest_type.strip() not in VALIDATE_ENV_BYTE_EXACT_FAMILIES:
		return
	env_overrides = manifest.get("env_overrides")
	if not isinstance(env_overrides, dict):
		return
	refused: list[str] = []
	for key, value in env_overrides.items():
		if str(key) in VALIDATE_ENV_CONTAINER_ONLY_KEYS:
			continue
		try:
			validate_env_literal(value)
		except ManifestSafetyError:
			refused.append(str(key))
			continue
		if str(key) in VALIDATE_ENV_JSON_LIST_OVERRIDE_KEYS:
			# A JSON-escaped newline decodes to a real one, which the runner would
			# split into separate checks; refused like custom_tests entries are. A
			# decoded NUL is refused too: the runner reads commands NUL-delimited, and
			# no command argument can hold a NUL anyway. The decoded value replaces the
			# manifest's custom_tests / skip_tests (schema: a list of strings), so an
			# object or a list with a non-string entry is refused as well: the runner
			# keeps only string entries and would drop the rest without a warning. Any
			# other decoded value (string, number, boolean, null) is refused too: the
			# runner iterates it directly, so a string runs one character per check and
			# the rest raise TypeError.
			try:
				decoded = json.loads(str(value))
			except RecursionError:
				# Nesting too deep to decode: refuse with the key-only error instead
				# of escaping main()'s handler as a traceback.
				refused.append(str(key))
				continue
			except ValueError:
				continue
			if not isinstance(decoded, list) or any(
				not isinstance(entry, str) or "\n" in entry or "\r" in entry or "\x00" in entry
				for entry in decoded
			):
				refused.append(str(key))
	if refused:
		refused.sort()
		raise ManifestSafetyError(
			"Manifest safety check failed: "
			+ ", ".join(f"/env_overrides/{key}" for key in refused)
			+ f" cannot be written to {ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} byte-exact for type "
			f"{manifest_type.strip()} (no line breaks, also none and no NUL in decoded "
			+ " / ".join(VALIDATE_ENV_JSON_LIST_OVERRIDE_KEYS)
			+ " entries, which must be a list of strings, not an object, a scalar or a list with non-string entries, "
			"and not nested too deeply to decode; a value holding a single quote must not also hold "
			"a double quote, backslash or $; a value must not end in a backslash)"
		)
	for plain_key, json_key, list_key, joiner in VALIDATE_ENV_PLAIN_LIST_DEFAULTS:
		# The generated plain default is what the runner reads when the *_JSON
		# override is empty; refuse it here instead of writing `''` (issue #10871).
		if plain_key in env_overrides or env_overrides.get(json_key) != "":
			continue
		entries = manifest.get(list_key)
		if not isinstance(entries, list):
			continue
		try:
			validate_env_literal(joiner.join(str(entry) for entry in entries))
		except ManifestSafetyError:
			raise ManifestSafetyError(
				f"Manifest safety check failed: /{list_key} cannot be written byte-exact to "
				f"{ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} {plain_key}, which the runner uses because "
				f"/env_overrides/{json_key} is empty (a joined value holding a single quote must not also "
				"hold a double quote, backslash or $, and must not end in a backslash)"
			) from None


def _flask_entry_target_parses(entry: str) -> bool:
	"""Parse the part after `:` as Flask's `find_app_by_string` does.

	Flask accepts only a bare name or a call on a bare name whose arguments are
	literals; anything else fails at container start with NoAppException.
	"""
	_module, sep, target = entry.partition(":")
	if not sep:
		return True
	try:
		expr = ast.parse(target, mode="eval").body
		if isinstance(expr, ast.Name):
			return True
		if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Name):
			return False
		for node in [*expr.args, *(kw.value for kw in expr.keywords)]:
			ast.literal_eval(node)
	except (SyntaxError, ValueError):
		return False
	return all(kw.arg is not None for kw in expr.keywords)


def enforce_flask_entry_target(manifest: dict[str, Any]) -> None:
	"""Reject a python-mongo-flask `entry` that is not a Flask app target.

	Only acts when `type` is python-mongo-flask and `entry` is a string; a
	missing entry keeps the template default (app.py) and a non-string entry is
	left to the schema. The raw value is never echoed (untrusted content).
	"""
	manifest_type = manifest.get("type")
	if not isinstance(manifest_type, str) or manifest_type.strip() != FLASK_ENTRY_FAMILY:
		return
	if "entry" not in manifest:
		return
	entry = manifest["entry"]
	if not isinstance(entry, str):
		return
	if (
		len(entry) > FLASK_ENTRY_MAX_LENGTH
		or FLASK_ENTRY_TARGET_PATTERN.match(entry) is None
		or FLASK_ENTRY_COMMAND_WORD_PATTERN.match(entry) is not None
		or FLASK_ENTRY_RESERVED_NAME_PATTERN.search(entry) is not None
		or not _flask_entry_target_parses(entry)
	):
		raise ManifestValidationError(
			f"Manifest validation failed: /entry for type {FLASK_ENTRY_FAMILY} must be a Flask app target "
			"(a module path or .py file, optionally with :app or a factory call such as :create_app()), "
			"not a shell command; for example `entry: app.py`"
		)


def resolve_family(manifest: dict[str, Any]) -> FamilySpec:
	manifest_type = manifest.get("type")
	if not isinstance(manifest_type, str) or not manifest_type.strip():
		raise FamilyResolutionError("Manifest key 'type' must be a non-empty string")
	manifest_type = manifest_type.strip()
	family = FAMILY_REGISTRY.get(manifest_type)
	if family is None:
		supported = ", ".join(sorted(FAMILY_REGISTRY.keys(), key=str))
		raise FamilyResolutionError(
			f"Unknown manifest type '{manifest_type}'. Supported types: {supported}"
		)
	return family


def _ensure_safe_relative_path(path: Path, *, what: str) -> None:
	if path.is_absolute():
		raise TemplateCollectionError(f"{what} must be relative, got absolute path '{path}'")
	if any(part == ".." for part in path.parts):
		raise TemplateCollectionError(f"{what} must not contain '..': '{path}'")


def _resolve_output_rel_path(family: FamilySpec, output_rel: Path) -> Path:
	family_aliases = RENDERED_OUTPUT_ALIASES.get(family.name, {})
	remapped = family_aliases.get(output_rel.as_posix())
	if remapped is None:
		return output_rel
	remapped_path = Path(remapped)
	_ensure_safe_relative_path(remapped_path, what="Rendered output alias path")
	return remapped_path


def collect_templates(templates_root: Path, family: FamilySpec) -> list[TemplateSpec]:
	if not templates_root.exists() or not templates_root.is_dir():
		raise TemplateCollectionError(f"Templates root is missing or not a directory: {templates_root}")

	template_dir_order = ["_shared", family.relative_dir]
	if family.relative_dir == "_shared":
		template_dir_order = ["_shared"]

	template_map: dict[str, TemplateSpec] = {}
	for relative_dir in template_dir_order:
		family_dir = templates_root / relative_dir
		if not family_dir.exists():
			if relative_dir == "_shared":
				raise TemplateCollectionError(f"Shared template directory not found: {family_dir}")
			continue
		if not family_dir.is_dir():
			raise TemplateCollectionError(f"Template family path is not a directory: {family_dir}")

		for template_path in sorted(path for path in family_dir.rglob("*.j2") if path.is_file()):
			template_rel_path = template_path.relative_to(templates_root)
			template_rel = template_rel_path.as_posix()
			output_rel = template_path.relative_to(family_dir)
			output_rel = output_rel.with_suffix("")
			_ensure_safe_relative_path(output_rel, what="Rendered output path")
			output_rel = _resolve_output_rel_path(family, output_rel)
			output_key = output_rel.as_posix()
			existing_template = template_map.get(output_key)
			if existing_template is not None:
				existing_is_shared = existing_template.template_rel_path.startswith("_shared/")
				current_is_shared = template_rel.startswith("_shared/")
				if not (existing_is_shared and not current_is_shared):
					raise TemplateCollectionError(
						f"Duplicate rendered output path '{output_key}' from template '{template_rel}' (conflicts with '{existing_template.template_rel_path}')"
					)
			template_map[output_key] = TemplateSpec(
				template_rel_path=template_rel,
				output_rel_path=output_rel,
			)

	template_specs = [template_map[key] for key in sorted(template_map.keys(), key=str)]
	if not template_specs:
		raise TemplateCollectionError(
			f"No templates found for family '{family.name}' under {templates_root}"
		)
	return template_specs


def build_render_context(manifest: dict[str, Any], family: FamilySpec) -> dict[str, Any]:
	stable_manifest = _stable_value(manifest)
	# python-mongo-flask: one resolved listen port (issue #10774). The compose
	# template resolves FLASK_RUN_PORT, else APP_PORT, else the manifest port; the
	# host-side probes (tests/11_http_smoke.sh, tests/30_graceful_shutdown.sh)
	# default APP_PORT to the manifest port. Resolve it here as well so every
	# template that reads the manifest port follows the override.
	# enforce_flask_port_overrides has already restricted both overrides to one
	# canonical port number. stable_manifest is a copy, the caller's manifest
	# (used by verify_env_overrides_rendered) keeps the original port.
	if family.name == FLASK_ENTRY_FAMILY:
		flask_env_overrides = stable_manifest.get("env_overrides")
		if isinstance(flask_env_overrides, dict):
			for flask_port_key in FLASK_PORT_OVERRIDE_KEYS:
				flask_port_value = flask_env_overrides.get(flask_port_key)
				if isinstance(flask_port_value, str) and PORT_STRING_PATTERN.match(flask_port_value):
					stable_manifest["port"] = int(flask_port_value)
					break
	slots = stable_manifest.get("slots")
	if not isinstance(slots, dict):
		slots = {}
	context: dict[str, Any] = {
		"family": family.name,
		"manifest": stable_manifest,
		"manifest_type": family.name,
		"slots": slots,
	}
	for key, value in stable_manifest.items():
		if key not in context:
			context[key] = value
	return context


def render_templates(
	template_specs: list[TemplateSpec],
	templates_root: Path,
	context: dict[str, Any],
) -> list[RenderedFile]:
	if Environment is None or FileSystemLoader is None or StrictUndefined is None:
		raise _missing_dependency_error("jinja2")

	environment = Environment(
		loader=FileSystemLoader(str(templates_root)),
		autoescape=False,
		keep_trailing_newline=True,
		undefined=StrictUndefined,
	)
	environment.filters["shell_quote"] = shell_quote
	environment.filters["validate_env_literal"] = validate_env_literal
	environment.filters["validate_env_plain_default"] = validate_env_plain_default
	environment.filters["compose_env_default"] = compose_env_default

	rendered_files: list[RenderedFile] = []
	for template_spec in template_specs:
		try:
			template = environment.get_template(template_spec.template_rel_path)
			rendered_content = template.render(**context)
		except TemplateError as exc:
			raise TemplateRenderError(
				f"Failed to render template '{template_spec.template_rel_path}': {exc}"
			) from exc
		rendered_files.append(
			RenderedFile(
				output_rel_path=template_spec.output_rel_path,
				content=_normalize_newlines(rendered_content),
			)
		)

	return rendered_files


def verify_env_overrides_rendered(
	manifest: dict[str, Any],
	family: FamilySpec,
	rendered_files: list[RenderedFile],
) -> None:
	"""Refuse a render whose templates drop or alter manifest env_overrides.

	Every key in env_overrides must reach services.app.environment of the
	rendered docker-compose.test.yml with its value intact. Compose `$`
	escaping (`$$`) is the only transformation that survives a YAML parse.
	When the family also renders validate.env (the host-side driver's env
	file), the last assignment of every key there must hold the value escaped
	the node families' way, or the exact value for VALIDATE_ENV_BYTE_EXACT_FAMILIES
	(whose VALIDATE_ENV_CONTAINER_ONLY_KEYS are not written there); families
	without a validate.env skip that check.
	Error messages name keys only, never values (they may hold test
	credentials).
	"""
	env_overrides = manifest.get("env_overrides")
	if not env_overrides:
		return
	if yaml is None:
		raise _missing_dependency_error("PyYAML")
	expected_keys = sorted(str(key) for key in env_overrides)

	def _refuse(missing: list[str]) -> EnvOverridesNotRenderedError:
		return EnvOverridesNotRenderedError(
			f"Manifest sets env_overrides but templates for family '{family.name}' do not render them "
			f"into services.app.environment of {ENV_OVERRIDES_COMPOSE_PATH.as_posix()} "
			f"(missing or altered: {', '.join(missing)}); refusing to drop them"
		)

	compose_file = next(
		(item for item in rendered_files if item.output_rel_path == ENV_OVERRIDES_COMPOSE_PATH),
		None,
	)
	if compose_file is None:
		raise _refuse(expected_keys)
	# Parse the way docker compose does (go-yaml v3, YAML 1.2 core schema).
	# SafeLoader is YAML 1.1: it reads unquoted on/off/yes/no as bool, which
	# compose keeps as strings. So drop the YAML 1.1 bool and null resolvers, then
	# re-add only the YAML 1.2 core spellings. An unquoted override key such as
	# TRUE, False or NULL then resolves to bool/None here exactly as it does in
	# compose, and the render is refused instead of delivering a mangled key.
	# Merge keys still resolve.
	class _EnvOverridesVerifyLoader(yaml.SafeLoader):
		pass

	_EnvOverridesVerifyLoader.yaml_implicit_resolvers = {
		first: [
			(tag, regexp)
			for tag, regexp in resolvers
			if tag not in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:null")
		]
		for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
	}
	_EnvOverridesVerifyLoader.add_implicit_resolver(
		"tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
	)
	_EnvOverridesVerifyLoader.add_implicit_resolver(
		"tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]
	)
	try:
		compose = yaml.load(compose_file.content, Loader=_EnvOverridesVerifyLoader)
	except yaml.YAMLError:
		# Parser text is not echoed: it can quote override values.
		raise EnvOverridesNotRenderedError(
			f"Rendered {ENV_OVERRIDES_COMPOSE_PATH.as_posix()} for family '{family.name}' is not valid YAML; "
			"refusing to verify env_overrides (check the override values and the family templates)"
		) from None
	services = compose.get("services") if isinstance(compose, dict) else None
	app = services.get("app") if isinstance(services, dict) else None
	environment = app.get("environment") if isinstance(app, dict) else None
	if not isinstance(environment, dict):
		raise _refuse(expected_keys)
	missing: list[str] = []
	for key, value in env_overrides.items():
		expected = str(value).replace("$", "$$")
		rendered = environment.get(key)
		if rendered == expected:
			continue
		# node-hardhat-solidity trims HARDHAT_NETWORK before emitting it; for that
		# key only, a surrounding-whitespace-only difference is delivered, not dropped.
		if (
			family.name == "node-hardhat-solidity"
			and key == "HARDHAT_NETWORK"
			and isinstance(rendered, str)
			and rendered == expected.strip()
		):
			continue
		missing.append(str(key))
	missing.sort()
	# A key spelled as a YAML 1.2 bool/null word was rendered, but compose (like
	# the verifier above) reads it as bool/null rather than as that variable
	# name. Name the key spelling as the cause instead of blaming the templates.
	bool_null_word_keys = [
		key for key in missing if re.fullmatch(r"(?:true|True|TRUE|false|False|FALSE|null|Null|NULL)", key)
	]
	if bool_null_word_keys:
		# Also name any other key the templates dropped or altered (keys only, never
		# values), so one failed render reports every problem.
		other_missing = [key for key in missing if key not in bool_null_word_keys]
		other_clause = f"; also missing or altered: {', '.join(other_missing)}" if other_missing else ""
		raise EnvOverridesNotRenderedError(
			f"Manifest env_overrides keys {', '.join(bool_null_word_keys)} are YAML boolean/null words that "
			f"docker compose does not read as variable names; rename them{other_clause}"
		)
	if missing:
		raise _refuse(missing)
	_verify_env_overrides_in_validate_env(env_overrides, family, rendered_files, services)


def _validate_env_escaped(value: str) -> str:
	"""Escape a value the way the family validate.env.j2 override loops do."""
	return (
		value.replace("\\", "\\\\")
		.replace('"', '\\"')
		.replace("$", "\\$")
		.replace("`", "\\`")
		.replace("\r", "\\r")
		.replace("\n", "\\n")
	)


def _verify_env_overrides_in_validate_env(
	env_overrides: dict[str, Any],
	family: FamilySpec,
	rendered_files: list[RenderedFile],
	compose_services: Any = None,
) -> None:
	"""Refuse a rendered validate.env that drops or alters an env_override.

	Parses the file the way validate_driver.sh load_env_file does: blank lines
	and `#` comments are skipped, leading whitespace is ignored, one matching
	pair of surrounding quotes is stripped, and the last assignment wins. A
	line load_env_file would reject refuses the render (line number only).
	A missing validate.env is accepted only when no rendered compose service
	names it as an env_file (python-mongo-flask renders none on purpose).
	"""
	env_file = next(
		(item for item in rendered_files if item.output_rel_path == ENV_OVERRIDES_VALIDATE_ENV_PATH),
		None,
	)
	if env_file is None:
		env_file_refs: list[Any] = []
		services_map = compose_services if isinstance(compose_services, dict) else {}
		for service in services_map.values():
			declared = service.get("env_file") if isinstance(service, dict) else None
			for entry in declared if isinstance(declared, list) else [declared]:
				# Compose treats a long-form entry with `required: false` as optional.
				if isinstance(entry, dict) and entry.get("required") is False:
					continue
				env_file_refs.append(entry.get("path") if isinstance(entry, dict) else entry)
		# Compare the normalized path relative to the compose file's directory, so a
		# nested file such as config/validate.env is not mistaken for the driver's.
		if any(
			isinstance(ref, str) and posixpath.normpath(ref) == ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()
			for ref in env_file_refs
		):
			raise EnvOverridesNotRenderedError(
				f"Rendered {ENV_OVERRIDES_COMPOSE_PATH.as_posix()} for family '{family.name}' declares "
				f"{ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} as an env_file but the templates do not render it; "
				"refusing to drop env_overrides"
			)
		return
	reserved = sorted(
		str(key)
		for key in env_overrides
		if str(key) in ENV_OVERRIDES_DRIVER_RESERVED_KEYS
		or str(key).startswith(ENV_OVERRIDES_DRIVER_RESERVED_PREFIXES)
	)
	if reserved:
		# Keys only, never values (they may hold test credentials).
		raise ManifestSafetyError(
			"Manifest safety check failed: "
			+ ", ".join(f"/env_overrides/{key}" for key in reserved)
			+ f" cannot be overridden for family '{family.name}': validate_driver.sh exports "
			f"{ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} into the host-side driver, and these keys belong to "
			"the validation sandbox or the driver, or are read-only in Bash"
		)
	# The driver probes an explicit APP_URL with `curl -fsS --max-time 2 "${APP_URL}"`
	# (no `--`), so a value starting with `-` is read as a curl option (for example
	# `--version` exits 0 without a request) and the probe passes without contacting
	# the app. Such a value is never a URL; the empty-string opt-out stays allowed.
	app_url_override = env_overrides.get("APP_URL")
	if isinstance(app_url_override, str) and app_url_override.startswith("-"):
		raise ManifestSafetyError(
			"Manifest safety check failed: /env_overrides/APP_URL must not start with '-' "
			f"for family '{family.name}' (validate_driver.sh passes it to curl as the probe URL)"
		)
	assignments: dict[str, str] = {}
	for lineno, line in enumerate(env_file.content.split("\n"), start=1):
		# POSIX [:space:] only, as the driver's `${line%%[![:space:]]*}` strips.
		trimmed = line.rstrip("\r").lstrip(" \t\n\v\f\r")
		if not trimmed or trimmed.startswith("#"):
			continue
		match = ENV_FILE_ASSIGNMENT_PATTERN.match(trimmed)
		if match is None:
			# load_env_file fails fast on this line; refuse at render time instead.
			# The line content is not echoed: it can hold override values.
			raise EnvOverridesNotRenderedError(
				f"Rendered {ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} for family '{family.name}' has an "
				f"unparseable line {lineno}; refusing to write a file validate_driver.sh cannot load"
			)
		value = match.group(2)
		if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
			value = value[1:-1]
		assignments[match.group(1)] = value
	byte_exact = family.name in VALIDATE_ENV_BYTE_EXACT_FAMILIES
	missing = sorted(
		str(key)
		for key, value in env_overrides.items()
		if not (byte_exact and str(key) in VALIDATE_ENV_CONTAINER_ONLY_KEYS)
		and assignments.get(str(key)) != (str(value) if byte_exact else _validate_env_escaped(str(value)))
	)
	if byte_exact:
		# Container-only overrides must not reach the driver, and a generated default
		# must not shadow an override given under its alternate name (issue #10793).
		if "HOME" in env_overrides and "HOME" in assignments:
			missing.append("HOME")
		# An explicit APP_SERVICE="app" is required: without it the driver keeps an
		# APP_SERVICE inherited through the validation sandbox's env allowlist.
		if "APP_SERVICE" in env_overrides and assignments.get("APP_SERVICE") != "app":
			missing.append("APP_SERVICE")
		for alternate_key, generated_key in VALIDATE_ENV_ALTERNATE_NAME_DEFAULTS:
			if alternate_key in env_overrides and generated_key not in env_overrides and generated_key in assignments:
				missing.append(generated_key)
		missing.sort()
	if missing:
		raise EnvOverridesNotRenderedError(
			f"Manifest sets env_overrides but templates for family '{family.name}' do not render them "
			f"into {ENV_OVERRIDES_VALIDATE_ENV_PATH.as_posix()} "
			f"(missing or altered: {', '.join(missing)}); refusing to drop them"
		)


def _ensure_path_within_root(output_root: Path, candidate: Path) -> None:
	try:
		candidate.relative_to(output_root)
	except ValueError as exc:
		raise OutputWriteError(
			f"Refusing to write outside output root '{output_root}': '{candidate}'"
		) from exc


def write_outputs(output_root: Path, rendered_files: list[RenderedFile]) -> list[Path]:
	try:
		output_root.mkdir(parents=True, exist_ok=True)
	except OSError as exc:
		raise OutputWriteError(f"Failed creating output root '{output_root}': {exc}") from exc
	resolved_root = output_root.resolve()
	written_paths: list[Path] = []

	for rendered_file in sorted(rendered_files, key=lambda item: item.output_rel_path.as_posix()):
		target = (output_root / rendered_file.output_rel_path).resolve()
		_ensure_path_within_root(resolved_root, target)
		try:
			target.parent.mkdir(parents=True, exist_ok=True)
		except OSError as exc:
			raise OutputWriteError(
				f"Failed creating parent directory for '{target}': {exc}"
			) from exc
		try:
			with open(target, "w", encoding="utf-8", newline="") as handle:
				handle.write(rendered_file.content)
		except OSError as exc:
			raise OutputWriteError(f"Failed writing rendered file '{target}': {exc}") from exc
		if target.suffix == ".sh" and "_lib" not in rendered_file.output_rel_path.parts:
			try:
				target.chmod(target.stat().st_mode | 0o111)
			except OSError as exc:
				print(f"::warning::Failed setting executable bits on '{target}': {exc}")
		written_paths.append(target)

	return written_paths


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)

	manifest_path = Path(args.manifest)
	schema_path = Path(args.schema)
	templates_root = Path(args.templates_root)
	output_root = Path(args.output_root)

	try:
		manifest = load_manifest(manifest_path)
		# Before schema validation so the clear /entry message wins over the
		# schema mirror's generic "does not match" text.
		enforce_flask_entry_target(manifest)
		schema = load_schema(schema_path)
		validate_manifest(manifest, schema)
		enforce_shell_safe_manifest(manifest)
		enforce_flask_port_overrides(manifest)
		enforce_validate_env_list_entries(manifest)
		enforce_validate_env_override_values(manifest)
		family = resolve_family(manifest)
		template_specs = collect_templates(templates_root, family)
		context = build_render_context(manifest, family)
		context.setdefault("output_root_name", output_root.name or "validation")
		rendered_files = render_templates(template_specs, templates_root, context)
		verify_env_overrides_rendered(manifest, family, rendered_files)
		written_paths = write_outputs(output_root, rendered_files)
	except RenderValidationTemplatesError as exc:
		print(f"ERROR: {exc}", file=sys.stderr)
		return 1

	print(
		f"Rendered {len(written_paths)} file(s) for family '{family.name}' into '{output_root}'.",
		flush=True,
	)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
