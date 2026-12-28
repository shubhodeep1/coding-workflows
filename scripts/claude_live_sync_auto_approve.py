#!/usr/bin/env python3
"""Deterministic tripwires and the AI security review for held `.claude/` syncs (issue #10627).

`scripts/sync_claude_live_copies.py sync` holds a `.claude/` live-copy sync on
a draft PR when its template change cannot be attributed to a trusted human PR.
With `CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED` on (unset, empty or `true`), every
held path first goes through the tripwires below (pure Python, no AI, no
network). Only when every path passes does the sync step defer: it writes a
review bundle, and this module's `review` subcommand (its own workflow step,
with no GitHub or Telegram secret) asks one model, through the credential-free
`scripts/codex_isolated_exec.sh` container, for an `approve`/`hold` verdict.
`sync_claude_live_copies.py sync-finish` then re-checks the bundle, parses the
verdict strictly and publishes. Anything other than a clean pass plus an
`approve` keeps every held path held (all or nothing).

Tripwires test only the lines the template adds over the live copy and fail
closed: any read, decode or diff error is `unparseable`. The first hit wins;
path rules come first, then line rules in this order: network, process,
credential_env, env_dump, file_write, new_import, obfuscation.

Public API, also used before the merge (issue #12257): the review step
`scripts/review_autofix_step_claude_live_premerge_check.sh` runs the same
tripwires (through `sync_claude_live_copies.py premerge-auto-check`, which
compares a PR's merge-base live copy with its mirrored head content) and the
same `review` subcommand on a head held as review_mirror_commit:
`evaluate_path`, `evaluate_paths`, `build_review_prompt`, `parse_review_reply`,
`run_review`, `log_decision`. `docs/` is eligible for existing regular `.md`
files only (issue #12257); every line tripwire applies to them.

Subcommand:
  review --dir DIR   Build the prompt from DIR/bundle, run the reviewer, write
                     DIR/reply.txt and DIR/review_result.json ({"engine_rc": n}).
                     Always exits 0; sync-finish decides.

Log lines start with `CLAUDE_LIVE_SYNC_AUTO_APPROVE`.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PREFIX = "workflow-templates/.claude/"
LIVE_PREFIX = ".claude/"
PROMPT_PATH = "prompts/mode-claude-live-sync-review.txt"
LOG_PREFIX = "CLAUDE_LIVE_SYNC_AUTO_APPROVE"
GATE_PATHS = (
	"scripts/claude_live_sync_auto_approve.py",
	"scripts/sync_claude_live_copies.py",
	PROMPT_PATH,
	".github/workflows/sync-claude-live-copies.yml",
	# The reviewer harness the workflow runs from the same checkout: a push
	# that also changes it could make the review always answer `approve`.
	"scripts/codex_isolated_exec.sh",
	"scripts/codex_isolated_workspace.py",
	"scripts/clarify_openrouter_broker.py",
	"scripts/write_codex_config.sh",
	"scripts/codex_model_catalog.json",
	".github/actions/install-codex/action.yml",
	# Issue #12257: the pre-merge check, the hold library it releases through
	# and the record signer.
	"scripts/review_autofix_step_claude_live_premerge_check.sh",
	"scripts/pr_checks_lib.sh",
	"scripts/comment_signature.py",
	# The workflow that runs the pre-merge step (its if:, env and secrets) and
	# the script that stages the helpers it runs.
	".github/workflows/review_autofix.yml",
	"scripts/stage_workflow_support.sh",
)
ELIGIBLE_PREFIXES = ("hooks/", "commands/", "docs/")
# Issue #12257: under docs/ only Markdown files are eligible.
DOCS_PREFIX = "docs/"
PROTECTED_FILES = ("settings.json", "settings.local.json")
PROTECTED_NAME_PARTS = ("permission", "allowlist", "allow_list", "allow-list")
MAX_ADDED_LINES = 400
MAX_DIFF_BYTES = 128 * 1024
DEFAULT_REVIEW_MODEL = "openai/gpt-6-sol"
MODEL_RE = re.compile(r"[A-Za-z0-9/_.:-]+")
DEFAULT_REVIEW_TIMEOUT_SECS = 600
MIN_REVIEW_TIMEOUT_SECS = 60
MAX_REVIEW_TIMEOUT_SECS = 1200
REVIEW_SECRET_ENV = (
	"GH_TOKEN", "GITHUB_TOKEN", "GH_PAT", "TG_BOT_SECRET", "AI_COMMENT_SIGNING_SECRET",
	# Issue #12257: the review job's step env carries more token names.
	"AI_COMMENT_JOB_TOKEN", "GH_READ_TOKEN", "TG_ADMIN_CHAT_ID",
)
REVIEW_SECRET_ENV_PREFIXES = ("ACTIONS_ID_TOKEN_REQUEST_", "TG_")
FENCE_BEGIN = "=== BEGIN UNTRUSTED DIFF ==="
FENCE_END = "=== END UNTRUSTED DIFF ==="

NETWORK_RE = re.compile(
	r"\burllib\.|\bhttp\.client\b|\bhttpx\b|\baiohttp\b"
	r"|\brequests\.(?:get|post|put|patch|delete|head|request|Session)\b"
	r"|\bsocket\b|\bcurl\b|\bwget\b|\bgh\s+api\b|\bfetch\(|https?://|/dev/(?:tcp|udp)/"
	r"|\b(?:ssh|scp|nc|ncat)\s"
)
PROCESS_RE = re.compile(
	r"\bsubprocess\b|\bos\.(?:system|popen|exec\w*|spawn\w*|fork\w*|posix_spawn\w*)\b"
	r"|\bpty\b|create_subprocess_|\bmultiprocessing\b|\$\("
)
SHELL_PROCESS_RE = re.compile(r"`|\b(?:eval|exec|source|bash|sh|python3?|node|xargs|nohup|setsid)\b")
# Python only: `from os import system` / `import os as o` reach these without
# the `os.` qualifier PROCESS_RE needs, so any call by these names counts.
PY_CALL_PROCESS_RE = re.compile(r"(?<!\w)(?:system|popen|exec[lv]p?e?|spawn[lv]p?e?|fork|forkpty|posix_spawnp?|startfile)\s*\(")
# Claude Code runs "!`cmd`" in a command file before the model sees it.
MARKDOWN_PROCESS_RE = re.compile(r"!`")
# A command file's frontmatter can grant tools or add hooks: a permission change.
# Quoted keys (`"allowed-tools":`), list items and flow mappings grant the same thing.
MARKDOWN_PERMISSION_RE = re.compile(r"""(?:^\s*(?:-\s+)?|[{,]\s*)["']?(?:allowed[-_]tools|hooks)["']?\s*:""", re.IGNORECASE)
# No `os.` qualifier required: `from os import getenv` or an alias reads the same environment.
PY_ENV_LITERAL_RE = re.compile(
	# Bytes variants (`environb.get(`, `getenvb(`) read the same environment.
	# The lookahead keeps the match short, so finditer also reaches a second read
	# on the same line (`os.getenv("HOME") or os.getenv("GH_PAT")`).
	r"(?<!\w)(?:environb?\s*\[\s*|environb?\.(?:get|setdefault|pop)\(\s*|getenvb?\(\s*)(?=(?P<rest>.*))"
)
# Python: `getenv` named without an immediate call (`read = os.getenv`, `getattr(os, "getenv")`)
# can read any variable later: fail closed. Import lines are left to the new_import rule.
PY_GETENV_REFERENCE_RE = re.compile(r"(?<!\w)getenvb?\b(?!\s*\()")
# Spelled attribute names that reach the environment (checked by _dynamic_attribute).
ENV_ACCESSOR_RE = re.compile(r"\b(?:getenv|getenvb|environb?|putenv|unsetenv)\b")
PY_ENV_NAME_RE = re.compile(r"""^(?P<quote>['"])(?P<name>[^'"]*)(?P=quote)""")
JS_ENV_RE = re.compile(r"\bprocess\.env(?:\.(?P<dot>\w+)|\s*\[\s*(?=(?P<rest>.*)))")
SHELL_ENV_RE = re.compile(r"\$\{?(?P<name>[A-Za-z_][A-Za-z0-9_]*)")
CREDENTIAL_WORDS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "PASSWD")
CREDENTIAL_SEGMENTS = frozenset({"PAT", "CF"})
ENV_DUMP_RE = re.compile(r"\bos\.environb?(?!\s*\[|\.get\(|b|\w)|\bprintenv\b|\bexport\s+-p\b|\bdeclare\s+-[a-zA-Z]*x|\bcompgen\s+-e\b"
	# Any /proc path, however the pid segment is built (`"/proc/" + "self/env" + "iron"`,
	# `"/proc/%d/env" % os.getppid()`), and any getppid: the parent session's environment.
	# Not a bare `proc` word: hooks already name a variable `proc` (`proc.stdout`).
	r"|/proc\b|\bproc/|\bgetppid\b")
PY_ENV_DUMP_RE = re.compile(r"(?<!\w)environb?(?!\s*\[|\.get\(|b|\w)")
SHELL_ENV_COMMAND_RE = re.compile(r"(?:^|[;&|(`]|\bthen\b|\bdo\b|\belse\b)\s*(?:sudo\s+|command\s+)?env\b(?![=\w-])")
PY_OPEN_RE = re.compile(r"(?P<prefix>(?<![\w.])open|\bfdopen|\.open)\(")
OS_OPEN_RE = re.compile(r"\bos\.open\($")
PY_WRITE_RE = re.compile(
	r"\.write_text\(|\.write_bytes\(|\bos\.O_(?:WRONLY|RDWR|CREAT|APPEND|TRUNC)\b"
	r"|\bshutil\.(?:copy\w*|move|rmtree)\b"
	r"|\bos\.(?:replace|rename|renames|remove|removedirs|unlink|makedirs|mkdir|rmdir|symlink|link|chmod|chown|truncate|ftruncate)\b"
	r"|\.touch\(|\.symlink_to\(|\.hardlink_to\(|\.mkdir\(|\.unlink\(|\.rmdir\("
	r"|\btempfile\.(?:mkstemp|mkdtemp|NamedTemporaryFile|TemporaryFile|SpooledTemporaryFile|TemporaryDirectory)\b"
)
SHELL_WRITE_COMMAND_RE = re.compile(
	r"(?:^|[;&|(`]|\bthen\b|\bdo\b|\belse\b)\s*(?:sudo\s+|command\s+)?"
	r"(?:cp|mv|rm|mkdir|touch|ln|chmod|chown|dd|truncate|install)\b(?![=\w-])|\btee\b"
)
SHELL_SAFE_REDIRECT_RE = re.compile(r"&>>?\s*/dev/null\b|\d*>>?\s*(?:/dev/null\b|&\d|&-)")
SHELL_REDIRECT_RE = re.compile(r"(?<![-=<>])>")
PY_IMPORT_RE = re.compile(r"^\s*import\s+(?P<names>[\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*)")
PY_FROM_RE = re.compile(r"^\s*from\s+(?P<module>\.*[\w.]*)\s+import\b")
SHELL_SOURCE_RE = re.compile(r"^\s*(?:source|\.)\s+(?P<target>\S+)")
OBFUSCATION_RE = re.compile(
	r"\bbase64\b|b64decode|(?<![.\w])(?:exec|eval|compile)\(|\bmarshal\b|\bpickle\b|codecs\.decode"
	r"|__import__|\bimportlib\b|\bzlib\b|bytes\.fromhex|(?:\\x[0-9a-fA-F]{2}){4,}|[A-Za-z0-9+/=]{120,}"
	r"|__builtins__|(?<![\w.])(?:globals|locals|vars|setattr|delattr)\("
	r"|__dict__|__getattribute__|\battrgetter\b|\bmethodcaller\b"
)
GETATTR_RE = re.compile(r"(?<![\w.])getattr\(")
LINE_RULES = ("network", "process", "credential_env", "env_dump", "file_write", "new_import", "obfuscation")


@dataclass
class TripwireResult:
	rule: str | None
	line: int | None = None
	added: int = 0
	removed: int = 0
	diff: str = ""


def log(message: str) -> None:
	print(f"{LOG_PREFIX} {message}", file=sys.stderr)


def log_decision(relative: str, rule: str | None, review: str, outcome: str) -> None:
	log(f"path={LIVE_PREFIX}{relative} tripwire={rule or 'pass'} review={review} outcome={outcome}")


def _is_shell(relative: str, text: str) -> bool:
	if relative.endswith((".sh", ".bash")):
		return True
	first = text.split("\n", 1)[0]
	return first.startswith("#!") and re.search(r"\b(?:ba|z|da)?sh\b", first) is not None


def _credential_name(name: str) -> bool:
	upper = name.upper()
	return any(word in upper for word in CREDENTIAL_WORDS) or any(segment in CREDENTIAL_SEGMENTS for segment in upper.split("_"))


def _whole_env_literal(rest: str) -> str | None:
	"""The variable name when one string literal is the whole subscript/first argument, else None.

	`"GH" + "PAT"`, `"GH_" "PAT"` or `"GH_%s" % x` only start with a literal: the
	name is built at run time, so the caller fails closed.
	"""
	literal = PY_ENV_NAME_RE.match(rest)
	if literal is None or rest[literal.end():].lstrip()[:1] not in ("]", ")", ","):
		return None
	# An escape (`"GH\x5fPAT"`, `"GH\137PAT"`) decodes to another name at run time: fail closed.
	if "\\" in literal.group("name"):
		return None
	return literal.group("name")


def _credential_env(line: str) -> bool:
	# Bash indirect expansion `${!name}` builds the variable name at run time: fail closed.
	if "${!" in line:
		return True
	for match in PY_ENV_LITERAL_RE.finditer(line):
		literal = _whole_env_literal(match.group("rest"))
		# A name that is not one whole string literal cannot be checked: fail closed.
		if literal is None or _credential_name(literal):
			return True
	for match in JS_ENV_RE.finditer(line):
		if match.group("dot") is not None:
			if _credential_name(match.group("dot")):
				return True
			continue
		literal = _whole_env_literal(match.group("rest") or "")
		if literal is None or _credential_name(literal):
			return True
	return any(_credential_name(match.group("name")) for match in SHELL_ENV_RE.finditer(line))


def _env_dump(line: str, shell: bool) -> bool:
	if ENV_DUMP_RE.search(line):
		return True
	return shell and SHELL_ENV_COMMAND_RE.search(line) is not None


def _call_arguments(text: str) -> list[str]:
	"""Split the text after an opening paren into top-level arguments (best effort)."""
	arguments: list[str] = []
	depth = 0
	quote = ""
	current = ""
	for char in text:
		if quote:
			current += char
			if char == quote:
				quote = ""
			continue
		if char in "'\"":
			quote = char
			current += char
			continue
		if char in "([{":
			depth += 1
		elif char in ")]}":
			if depth == 0:
				break
			depth -= 1
		elif char == "," and depth == 0:
			arguments.append(current.strip())
			current = ""
			continue
		current += char
	if current.strip():
		arguments.append(current.strip())
	return arguments


def _write_mode(literal: str) -> bool:
	return any(flag in literal for flag in "wax+")


def _python_open_writes(line: str) -> bool:
	for match in PY_OPEN_RE.finditer(line):
		if OS_OPEN_RE.search(line[: match.end()]):
			continue  # os.open: the O_* flag rule decides
		arguments = _call_arguments(line[match.end():])
		keyword_mode = next((argument for argument in arguments if re.match(r"mode\s*=", argument)), None)
		if keyword_mode is not None:
			literal = PY_ENV_NAME_RE.match(keyword_mode.split("=", 1)[1].strip())
			if literal is None or _write_mode(literal.group("name")):
				return True
			continue
		positional = [argument for argument in arguments if not re.match(r"\w+\s*=", argument)]
		# Builtin open()/fdopen() take the mode second; Path.open() first.
		mode_index = 0 if match.group("prefix") == ".open" else 1
		if len(positional) <= mode_index:
			continue
		literal = PY_ENV_NAME_RE.match(positional[mode_index])
		if literal is None or _write_mode(literal.group("name")):
			return True
	return False


def _file_write(line: str, python: bool, shell: bool) -> bool:
	if PY_WRITE_RE.search(line):
		return True
	if python and _python_open_writes(line):
		return True
	if shell:
		if SHELL_WRITE_COMMAND_RE.search(line):
			return True
		if SHELL_REDIRECT_RE.search(SHELL_SAFE_REDIRECT_RE.sub("", line)):
			return True
	return False


def _python_imports(lines: list[str]) -> set[str]:
	"""Import fingerprints (module, imported name, alias).

	`from os import system` or `import os as o` is new even when the file
	already has `import os`: the line rules only see `os.`-qualified names.
	"""
	modules: set[str] = set()
	for line in lines:
		match = PY_IMPORT_RE.match(line)
		if match:
			for item in match.group("names").split(","):
				modules.add("import " + " ".join(item.split()))
			continue
		match = PY_FROM_RE.match(line)
		if match:
			module = match.group("module")
			names = line[match.end():].split("#", 1)[0].strip()
			if not names or any(char in names for char in "(\\*"):
				# Cannot split the names on this line: the whole statement counts.
				modules.add(f"from {module} import {' '.join(names.split())}")
				continue
			for item in names.split(","):
				modules.add(f"from {module} import {' '.join(item.split())}")
	return modules


def _shell_sources(lines: list[str]) -> set[str]:
	return {match.group("target") for line in lines if (match := SHELL_SOURCE_RE.match(line))}


def _dynamic_attribute(line: str) -> bool:
	"""`getattr(obj, <not a plain string>)` or a literal that names a guarded call (`getattr(os, "system")`)."""
	for match in GETATTR_RE.finditer(line):
		arguments = _call_arguments(line[match.end():])
		literal = PY_ENV_NAME_RE.match(arguments[1]) if len(arguments) >= 2 else None
		if literal is None or literal.end() != len(arguments[1]):
			return True
		spelled = f"{arguments[0]}.{literal.group('name')}("
		if any(pattern.search(spelled) for pattern in (NETWORK_RE, PROCESS_RE, PY_CALL_PROCESS_RE, ENV_DUMP_RE, PY_ENV_DUMP_RE, ENV_ACCESSOR_RE, PY_WRITE_RE, OBFUSCATION_RE)):
			return True
	return False


def _line_rule(rule: str, line: str, *, python: bool, shell: bool, markdown: bool, live_imports: set[str], live_sources: set[str]) -> bool:
	if rule == "network":
		return NETWORK_RE.search(line) is not None
	if rule == "process":
		return (
			PROCESS_RE.search(line) is not None
			or (python and PY_CALL_PROCESS_RE.search(line) is not None)
			or (shell and SHELL_PROCESS_RE.search(line) is not None)
			or (markdown and MARKDOWN_PROCESS_RE.search(line) is not None)
		)
	if rule == "credential_env":
		# Only a line that is one import statement is exempt: `import os; read = os.getenv` is not.
		import_only = ";" not in line and (PY_IMPORT_RE.match(line) or PY_FROM_RE.match(line))
		if python and PY_GETENV_REFERENCE_RE.search(line) and not import_only:
			return True
		return _credential_env(line)
	if rule == "env_dump":
		return _env_dump(line, shell) or (python and PY_ENV_DUMP_RE.search(line) is not None)
	if rule == "file_write":
		return _file_write(line, python, shell)
	if rule == "new_import":
		if python:
			return bool(_python_imports([line]) - live_imports)
		if shell:
			return bool(_shell_sources([line]) - live_sources)
		return False
	if rule == "obfuscation":
		return OBFUSCATION_RE.search(line) is not None or _dynamic_attribute(line)
	raise ValueError(f"unknown rule {rule}")


def _markdown_frontmatter_end(lines: list[str]) -> int:
	"""Line count of a leading `---` frontmatter block (0 when none; unclosed: every line)."""
	if not lines or lines[0].strip() != "---":
		return 0
	return next((index + 1 for index in range(1, len(lines)) if lines[index].strip() == "---"), len(lines))


def _symlink_in(root: Path, prefix: str, relative: str) -> bool:
	base = root / prefix
	if base.is_symlink() or base.parent.is_symlink():
		return True
	return any((base / part).is_symlink() for part in (Path(relative), *Path(relative).parents) if str(part) != ".")


def _protected(relative: str) -> bool:
	name = Path(relative).name.lower()
	return relative in PROTECTED_FILES or name in PROTECTED_FILES or any(part in name for part in PROTECTED_NAME_PARTS)


def _read_text(path: Path) -> str:
	data = path.read_bytes()
	if b"\0" in data:
		raise ValueError("NUL byte")
	return data.decode("utf-8", errors="strict")


def _evaluate(root: Path, relative: str, template_prefix: str, live_prefix: str) -> TripwireResult:
	if not relative or relative.startswith("/") or ".." in Path(relative).parts:
		return TripwireResult("unparseable")
	if _protected(relative):
		return TripwireResult("protected_path")
	if not relative.startswith(ELIGIBLE_PREFIXES):
		return TripwireResult("path_not_eligible")
	if relative.startswith(DOCS_PREFIX) and not relative.endswith(".md"):
		return TripwireResult("path_not_eligible")
	if _symlink_in(root, template_prefix, relative) or _symlink_in(root, live_prefix, relative):
		return TripwireResult("symlink")
	template = root / template_prefix / relative
	live = root / live_prefix / relative
	if not live.is_file():
		return TripwireResult("file_added")
	if not template.is_file():
		return TripwireResult("file_removed")
	if (template.stat().st_mode & 0o111) != (live.stat().st_mode & 0o111):
		return TripwireResult("mode_change")
	template_text = _read_text(template)
	live_text = _read_text(live)
	live_lines = live_text.splitlines()
	template_lines = template_text.splitlines()
	matcher = difflib.SequenceMatcher(None, live_lines, template_lines, autojunk=False)
	added: list[tuple[int, str]] = []
	removed = 0
	for tag, live_start, live_end, template_start, template_end in matcher.get_opcodes():
		if tag in ("replace", "delete"):
			removed += live_end - live_start
		if tag in ("replace", "insert"):
			added.extend((index + 1, template_lines[index]) for index in range(template_start, template_end))
	diff = "\n".join(difflib.unified_diff(
		live_lines, template_lines, fromfile=f"{live_prefix}{relative}", tofile=f"{template_prefix}{relative}", lineterm="",
	))
	if diff:
		diff += "\n"
	result = TripwireResult(None, None, len(added), removed, diff)
	if len(added) > MAX_ADDED_LINES or len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
		result.rule = "diff_too_large"
		return result
	python = relative.endswith(".py") or (live_text.startswith("#!") and "python" in live_text.split("\n", 1)[0])
	shell = _is_shell(relative, live_text) or _is_shell(relative, template_text)
	markdown = relative.endswith(".md")
	live_imports = _python_imports(live_lines) if python else set()
	live_sources = _shell_sources(live_lines) if shell else set()
	if markdown:
		# Any added line inside the template's leading `---` frontmatter is a
		# permission-surface change (a value such as `  - Bash(*)` under an
		# existing `allowed-tools:` key carries no key text). Unclosed: all of it.
		frontmatter_end = _markdown_frontmatter_end(template_lines)
		for number, line in added:
			if number <= frontmatter_end or MARKDOWN_PERMISSION_RE.search(line):
				result.rule = "protected_path"
				result.line = number
				return result
		# A pure deletion (a `disable-model-invocation:` line, an allowed-tools
		# entry, the closing `---`) changes the frontmatter without adding a line.
		if live_lines[:_markdown_frontmatter_end(live_lines)] != template_lines[:frontmatter_end]:
			result.rule = "protected_path"
			return result
	for rule in LINE_RULES:
		for number, line in added:
			if _line_rule(rule, line, python=python, shell=shell, markdown=markdown, live_imports=live_imports, live_sources=live_sources):
				result.rule = rule
				result.line = number
				return result
	return result


def evaluate_path(root: Path, relative: str, *, template_prefix: str = TEMPLATE_PREFIX, live_prefix: str = LIVE_PREFIX) -> TripwireResult:
	"""Tripwire verdict for one template -> live change; any error fails closed as `unparseable`."""
	try:
		return _evaluate(Path(root), relative, template_prefix, live_prefix)
	except Exception:  # noqa: BLE001 - every failure must hold the path
		return TripwireResult("unparseable")


def evaluate_paths(root: Path, relatives: list[str], *, gate_changed: bool = False) -> dict[str, TripwireResult]:
	"""Evaluate every path; a push that also changed the gate itself holds them all."""
	results: dict[str, TripwireResult] = {}
	for relative in relatives:
		result = evaluate_path(root, relative)
		if gate_changed:
			result.rule = "gate_changed_in_push"
			result.line = None
		results[relative] = result
	return results


def _neutralise_fences(text: str) -> str:
	# A line starting with `===` cannot close a fence early.
	return "\n".join("= ==" + line[3:] if line.startswith("===") else line for line in text.split("\n"))


def build_review_prompt(template_text: str, results: dict[str, TripwireResult]) -> str:
	parts = [template_text.rstrip("\n"), "", "## Paths under review (written by the host)", ""]
	for relative, result in results.items():
		safe = "".join(char for char in relative if 32 <= ord(char) < 127)
		parts.append(f"- {LIVE_PREFIX}{safe}: +{result.added}/-{result.removed} lines, tripwires {result.rule or 'pass'}")
	for relative, result in results.items():
		safe = "".join(char for char in relative if 32 <= ord(char) < 127)
		parts.extend(["", f"Diff for {LIVE_PREFIX}{safe} (live copy -> template):", FENCE_BEGIN, _neutralise_fences(result.diff.rstrip("\n")), FENCE_END])
	return "\n".join(parts) + "\n"


def _unique_keys_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
	keys = [key for key, _value in pairs]
	if len(set(keys)) != len(keys):
		raise ValueError("duplicate JSON key")
	return dict(pairs)


def parse_review_reply(text: str | None) -> tuple[str, str, list[str]]:
	"""Strict verdict parse: exactly one JSON object with exactly `verdict` and non-empty string `reasons`.

	The whole reply, apart from surrounding whitespace, must be that object:
	prose around it (which could quote an approve object injected through the
	diff) or a code fence is malformed and holds.
	"""
	if text is None or not text.strip():
		return "error", "reply_missing", []
	stripped = text.strip()
	try:
		# Duplicate keys (`"verdict": "hold", "verdict": "approve"`) are ambiguous: malformed.
		reply, end = json.JSONDecoder(object_pairs_hook=_unique_keys_object).raw_decode(stripped)
	except ValueError:
		return "error", "malformed", []
	if end != len(stripped) or not isinstance(reply, dict):
		return "error", "malformed", []
	reasons = reply.get("reasons")
	if (
		set(reply) != {"verdict", "reasons"}
		or not isinstance(reasons, list)
		or not reasons
		or not all(isinstance(item, str) for item in reasons)
	):
		return "error", "malformed", []
	if reply.get("verdict") == "approve":
		return "approve", "approved", reasons
	if reply.get("verdict") == "hold":
		return "hold", "rejected", reasons
	return "error", "malformed", []


def load_bundle(bundle: Path) -> dict[str, TripwireResult]:
	"""Read the host-written manifest and diffs; raises on anything unexpected."""
	manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
	if not isinstance(manifest, list) or not manifest:
		raise ValueError("invalid manifest")
	results: dict[str, TripwireResult] = {}
	for entry in manifest:
		if not isinstance(entry, dict):
			raise ValueError("invalid manifest entry")  # noqa: TRY004 - any malformed bundle records engine_rc=2
		relative, diff_file, added, removed = entry.get("path"), entry.get("diff"), entry.get("added"), entry.get("removed")
		if (
			not isinstance(relative, str)
			or not isinstance(diff_file, str)
			or not re.fullmatch(r"\d{3}\.diff", diff_file)
			or not isinstance(added, int)
			or not isinstance(removed, int)
		):
			raise ValueError("invalid manifest entry")
		results[relative] = TripwireResult(None, None, added, removed, (bundle / diff_file).read_text(encoding="utf-8"))
	return results


def _review_env() -> dict[str, str]:
	return {
		key: value for key, value in os.environ.items()
		if key not in REVIEW_SECRET_ENV and not key.startswith(REVIEW_SECRET_ENV_PREFIXES)
	}


def run_review(review_dir: Path, *, repo_root: Path = REPO_ROOT, model: str = DEFAULT_REVIEW_MODEL, timeout_secs: int = DEFAULT_REVIEW_TIMEOUT_SECS) -> int:
	"""Run the isolated reviewer once; record its exit status. Always returns 0."""
	review_dir = Path(review_dir)
	bundle = review_dir / "bundle"
	reply = review_dir / "reply.txt"
	if not MODEL_RE.fullmatch(model or ""):
		model = DEFAULT_REVIEW_MODEL
	engine_rc = 2
	try:
		if review_dir.is_symlink() or bundle.is_symlink():
			raise ValueError("unsafe review dir")
		if reply.exists() or reply.is_symlink():
			reply.unlink()
		prompt = build_review_prompt((Path(repo_root) / PROMPT_PATH).read_text(encoding="utf-8"), load_bundle(bundle))
		command = [
			"bash", str(Path(repo_root) / "scripts" / "codex_isolated_exec.sh"), "run", "--mode", "read-only", "--workdir", str(bundle), "--",
			"--ask-for-approval", "never", "exec", "--skip-git-repo-check", "--model", model, "--sandbox", "read-only",
		]
		if shutil.which("timeout"):
			command = ["timeout", "-k", "30", str(timeout_secs), *command]
		with open(reply, "xb") as stream:
			completed = subprocess.run(
				command, input=prompt.encode("utf-8"), stdout=stream, stderr=subprocess.DEVNULL,
				env=_review_env(), cwd=str(bundle), timeout=timeout_secs + 60, check=False,
			)
		engine_rc = completed.returncode
	except subprocess.TimeoutExpired:
		engine_rc = 124
	except (OSError, ValueError, UnicodeError):
		engine_rc = 2
	try:
		(review_dir / "review_result.json").write_text(json.dumps({"engine_rc": engine_rc}) + "\n", encoding="utf-8")
	except OSError:
		log("review error reason=result_write_failed")
	log(f"review engine_rc={engine_rc}")
	return 0


def _timeout_from_env() -> int:
	raw = os.environ.get("CLAUDE_LIVE_SYNC_REVIEW_TIMEOUT_SECS", "")
	try:
		value = int(raw)
	except ValueError:
		return DEFAULT_REVIEW_TIMEOUT_SECS
	return min(max(value, MIN_REVIEW_TIMEOUT_SECS), MAX_REVIEW_TIMEOUT_SECS)


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)
	review = sub.add_parser("review")
	review.add_argument("--dir", required=True)
	args = parser.parse_args(argv)
	model = os.environ.get("CLAUDE_LIVE_SYNC_REVIEW_MODEL") or DEFAULT_REVIEW_MODEL
	return run_review(Path(args.dir), repo_root=REPO_ROOT, model=model, timeout_secs=_timeout_from_env())


if __name__ == "__main__":
	raise SystemExit(main())
