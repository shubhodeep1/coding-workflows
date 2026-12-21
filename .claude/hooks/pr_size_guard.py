#!/usr/bin/env python3
"""PreToolUse guard that stops a session from opening an over-limit PR.

Implements the enforcement paragraph of CLAUDE.md §31.A (small fixes only in
an interactive session; everything else goes through §31.B: plan, owner go,
an `ai:engine-claude` issue). Full text: `.claude/docs/s31-pr-size-guard.md`.

§31 used to be prose only, so a session that lost track of it could open a
large pull request directly (Refs shubhodeep1/tele-funtoken-msg-scoring#6670:
8 code files and 2 new env vars opened in-session). The owner's criterion
(2026-12-14): an interactive session cannot open a PR over the §31.A limit
unless the owner has allowed that specific PR, and the allowance can never
come from something the session can produce itself (a PR-body line, a commit
message, an env var, a branch name, another Claude's message).

What is checked (PR creation only; pushes to an existing PR are not):
  - `Bash`: `gh pr create` / `gh pr new`, `gh api repos/<o>/<r>/pulls` with
    method POST (explicit, or implied by fields without `-X GET`), and
    `gh api graphql` carrying a `createPullRequest` mutation.
  - `mcp__<server>__create_pull_request` from any MCP server.

How the diff is measured: locally with git only (no API call, §15). The base
is `origin/<base>` (or the default branch from `refs/remotes/origin/HEAD`,
falling back to `main`); an explicit base must resolve itself. The head is
every commit set the PR may carry (`origin/<head>` and the local branch, or,
with no head, local `HEAD` and `origin/<current branch>`), with the changed
paths counted together so unpushed commits are measured. A change is small (§31.A) when it touches at most
`PR_SIZE_GUARD_MAX_FILES` counted files (default 2; values 0-2 only, so the
variable can only tighten the limit) and changes no workflow
(`.github/workflows/**`, top-level `workflow-templates/*.yml`), no DB contract
(`db/contracts/**`) and introduces no env var name the base tree lacks. Tests
(`tests/**`, `test_*.py`, `*.test.*`) and `changelog.d/*.md` / `agents.d/*.md`
fragments are not counted.

Decision:
  - small, or a `claude/write-plan-*` head whose diff only touches
    `docs/plans/` plus fragments: allowed silently (exit 0);
  - otherwise, in a permission mode where a person answers prompts
    (`default`, `acceptEdits`, `plan`, `auto`): `permissionDecision: "ask"`,
    so only the person at the prompt can allow this one PR;
  - in every other mode (`bypassPermissions`, `dontAsk`, missing or unknown):
    deny (exit 2, reason on stderr). No person could answer a prompt there.

A PR the guard cannot measure (another repository than the local origin, a
head or base ref it cannot resolve, a directory change it cannot follow, a
request body or GraphQL query it cannot read, a mutation whose head and base
are not literal, a PR creation handed to `bash -c`, `eval`, `xargs` or another
executor that does not pass its words unchanged) is treated as over the limit. When one tool call opens
several PRs, every over-limit one is named in the same reason.

There is deliberately no session-settable off switch: turning the guard off
means removing it from `.claude/settings.json` in a reviewed change, as with
`pr_watch_guard.py`.

Exit codes (Claude Code hook protocol):
  0 — allow, or `ask` JSON on stdout.
  2 — block the tool call; stderr is fed back to Claude as the reason.

The guard must never break the session: an unreadable, invalid, or non-object
payload, a git failure or timeout, a missing sibling parser module, or an
internal evaluation error allows the call with a `systemMessage` warning, the
same fail-open contract as `pr_watch_guard.py`. Empty or whitespace-only input
is treated as an empty object and allowed silently.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import unicodedata
from pathlib import Path


# The exact `.claude/settings.json` matchers this hook is wired under. Kept
# here so the tests can assert the wiring and the hook agree.
SETTINGS_MATCHER_BASH = "Bash"
SETTINGS_MATCHER_MCP = "mcp__.*__create_pull_request"
SETTINGS_MATCHERS = (SETTINGS_MATCHER_BASH, SETTINGS_MATCHER_MCP)

DECISION_ASK = "ask"
DECISION_DENY = "deny"

# Permission modes in which a person answers the harness permission prompt
# (Claude Code hooks reference, "PreToolUse decision control": in auto mode a
# hook's `ask` goes to the prompt, not to the classifier). Every other mode,
# including a missing or unknown one, gets a deny: the docs do not say that a
# person sees a hook's `ask` in bypassPermissions or dontAsk mode.
ASK_PERMISSION_MODES = frozenset({"default", "acceptEdits", "plan", "auto"})

MAX_FILES_ENV = "PR_SIZE_GUARD_MAX_FILES"
DEFAULT_MAX_FILES = 2

# Matches the trailing tool-name segment of an MCP PR-creation tool.
CREATE_PR_TOOL_PATTERN = re.compile(r"(^|__)create_pull_request$")

# Cheap prefilter: a Bash command without any of these cannot create a PR
# through the paths this guard reads.
# `pr` may be followed by inherited `-R/--repo` flags before the subcommand
# (`gh pr -R o/r create`); `graphql` admits mutations read from a file.
_FAST_TRIGGER_RE = re.compile(
	r"\bpr(?:\s+(?:-R\s*|--repo[=\s]+)\S+)*\s+(?:create|new)\b|/pulls\b|createPullRequest|\bgraphql\b"
)
# Narrower than the prefilter: text handed to an executor, an executor heredoc
# or an unparseable `gh api` call counts as a hidden PR creation only when it
# names one (`pr create`, the `/pulls` endpoint itself, `createPullRequest`, or
# a GraphQL query read from a file). A read-only `graphql` call does not.
_HIDDEN_CREATE_RE = re.compile(
	r"\bpr(?:\s+(?:-R\s*|--repo[=\s]+)\S+)*\s+(?:create|new)\b|/pulls/?(?=[\s'\"]|$)|createPullRequest"
	r"|\bgraphql\b[^\n]*?(?:=@|--input)"
)
# Executors that pass their remaining words to the command unchanged, so a
# `gh` word among them is read as a direct call (`timeout 60 gh pr create`).
_VERBATIM_EXECUTORS = frozenset({"sudo", "doas", "timeout", "nice", "stdbuf"})
_REPO_FLAGS = ("-R", "--repo")
_MAX_REQUEST_FILE_BYTES = 1024 * 1024
_PULLS_ENDPOINT_RE = re.compile(r"^/?(?:https://api\.github\.com/)?repos/([^/\s]+)/([^/\s]+)/pulls/?$")
_GRAPHQL_ENDPOINT_RE = re.compile(r"^/?(?:https://api\.github\.com/)?graphql/?$")
_GRAPHQL_FIELD_RES = {
	"head": re.compile(r"headRefName\s*:\s*\"([^\"]*)\""),
	"base": re.compile(r"baseRefName\s*:\s*\"([^\"]*)\""),
	"title": re.compile(r"title\s*:\s*\"([^\"]*)\""),
}
# `headRefName: $h`: the value comes from the `-f h=...` field.
_GRAPHQL_VARIABLE_RES = {
	"head": re.compile(r"headRefName\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)"),
	"base": re.compile(r"baseRefName\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)"),
	"title": re.compile(r"title\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)"),
}
_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_SLUG_PART_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ASSIGNMENT_WORD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRITE_PLAN_HEAD_PREFIX = "claude/write-plan-"
_DIRECTORY_CHANGE_WORDS = frozenset({"cd", "pushd", "popd"})
# Commands that run text in the current shell, so a `cd` inside it moves every
# later command to a directory the guard cannot read.
_CURRENT_SHELL_RUNNERS = frozenset({"eval", "source", "."})
_MAX_SCANNED_TEXTS = 64

# `gh pr create` flags (gh 2.x) that take a value. Values of the flags this
# guard does not use are skipped so a body like `--body "-H x"` is not read as
# a head flag. Unknown flags are treated as boolean.
_PR_CREATE_VALUE_FLAGS = {
	"-H": "head",
	"--head": "head",
	"-B": "base",
	"--base": "base",
	"-t": "title",
	"--title": "title",
	"-R": "repo",
	"--repo": "repo",
	"-a": None,
	"--assignee": None,
	"-b": None,
	"--body": None,
	"-F": None,
	"--body-file": None,
	"-l": None,
	"--label": None,
	"-m": None,
	"--milestone": None,
	"-p": None,
	"--project": None,
	"--recover": None,
	"-r": None,
	"--reviewer": None,
	"-T": None,
	"--template": None,
}

# Paths that do not count toward the §31.A file limit.
_UNCOUNTED_PATH_RES = (
	re.compile(r"^tests/"),
	re.compile(r"(^|/)test_[^/]*\.py$"),
	re.compile(r"(^|/)[^/]*\.test\.[^/]+$"),
	re.compile(r"^changelog\.d/[^/]+\.md$"),
	re.compile(r"^agents\.d/[^/]+\.md$"),
)
_WORKFLOW_PATH_RES = (
	re.compile(r"^\.github/workflows/"),
	re.compile(r"^workflow-templates/[^/]+\.ya?ml$"),
)
_CONTRACT_PATH_RE = re.compile(r"^db/contracts/")
_FRAGMENT_PATH_RE = re.compile(r"^(?:changelog|agents)\.d/[^/]+\.md$")

_ENV_VAR_RES = (
	re.compile(r"os\.getenv\(\s*[\"']([A-Z_][A-Z0-9_]*)"),
	re.compile(r"os\.environ\[\s*[\"']([A-Z_][A-Z0-9_]*)"),
	re.compile(r"os\.environ\.get\(\s*[\"']([A-Z_][A-Z0-9_]*)"),
	re.compile(r"process\.env\.([A-Z_][A-Z0-9_]*)"),
	re.compile(r"\$\{\{\s*vars\.([A-Za-z_][A-Za-z0-9_]*)"),
)
_MAX_ENV_NAMES = 50
_ENV_DIFF_CONTEXT_LINES = 3

_GIT_TIMEOUT_SECONDS = 5
_MAX_LISTED_FILES = 20
_MAX_TITLE_CHARS = 120

_GH_API_GUARD_FILE = "gh_api_write_guard.py"
_gh_api_guard_module = None


class GuardSkipped(Exception):
	"""The guard cannot evaluate the call; it fails open with a warning."""


class GitFailure(GuardSkipped):
	"""A git command failed or timed out."""


# Plain classes rather than dataclasses: the tests and other hooks load this
# file with `importlib` without registering it in `sys.modules`, which
# `@dataclass` needs.
class PrRequest:
	"""One pull request the tool call would open."""

	def __init__(
		self,
		repo_slug: str = "",
		head: str = "",
		base: str = "",
		title: str = "",
		certain: bool = True,
		problem: str = "",
		cwd: str = "",
	):
		self.repo_slug = repo_slug
		self.head = head
		self.base = base
		self.title = title
		self.certain = certain
		self.problem = problem
		self.cwd = cwd
		# True when `cwd` came from a `cd` in the command: a directory that is
		# not a git checkout is then unmeasurable, not a fail-open git error.
		self.cwd_from_command = False


class Measurement:
	"""The local diff of one PR request."""

	def __init__(self, head_branch: str, paths: list[str] | None = None, new_env_vars: list[str] | None = None):
		self.head_branch = head_branch
		self.paths = list(paths or [])
		self.new_env_vars = list(new_env_vars or [])
		# Set when the env-var step failed (git error or timeout); the path
		# verdict still stands, and `evaluate` fails open only when it is small.
		self.env_check_error = ""


class Unmeasurable:
	"""A PR request the guard cannot measure locally."""

	def __init__(self, reason: str):
		self.reason = reason


def _load_gh_api_guard():
	"""Load the sibling `gh_api_write_guard.py` for its shell parsers."""
	global _gh_api_guard_module
	if _gh_api_guard_module is not None:
		return _gh_api_guard_module
	path = Path(__file__).resolve().parent / _GH_API_GUARD_FILE
	name = "pr_size_guard_gh_api_write_guard"
	try:
		spec = importlib.util.spec_from_file_location(name, path)
		if spec is None or spec.loader is None:
			raise ImportError(f"{_GH_API_GUARD_FILE} unavailable")
		module = importlib.util.module_from_spec(spec)
		sys.modules[name] = module
		try:
			spec.loader.exec_module(module)
		except BaseException:
			sys.modules.pop(name, None)
			raise
	except Exception as exc:  # noqa: BLE001 - fail open in main
		raise GuardSkipped(f"could not load {_GH_API_GUARD_FILE} ({exc})") from exc
	_gh_api_guard_module = module
	return module


def _sanitize(text: object, limit: int) -> str:
	"""Drop control/format characters and cap the length of shown text."""
	if not isinstance(text, str):
		return ""
	cleaned = "".join(ch for ch in text if not unicodedata.category(ch).startswith("C")).strip()
	if len(cleaned) > limit:
		cleaned = cleaned[: limit - 1] + "…"
	return cleaned


def _max_files() -> int:
	"""The §31.A file limit; the env var can only tighten it (0-2)."""
	value = os.environ.get(MAX_FILES_ENV, "").strip()
	if re.fullmatch(r"[0-2]", value):
		return int(value)
	return DEFAULT_MAX_FILES


def _normalize_repo(value: str) -> str:
	"""`owner/repo`, `github.com/owner/repo` or a URL to `owner/repo`.

	Any other value keeps an `unreadable:` marker so it never equals the local
	slug, which makes the request unmeasurable (ask/deny).
	"""
	value = value.strip()
	for prefix in ("https://", "http://"):
		if value.startswith(prefix):
			value = value[len(prefix) :]
	value = value.rstrip("/")
	if value.endswith(".git"):
		value = value[: -len(".git")]
	parts = value.split("/")
	if len(parts) == 3 and parts[0] == "github.com":
		parts = parts[1:]
	if len(parts) == 2 and all(_SLUG_PART_RE.match(part) for part in parts):
		return "/".join(parts)
	return f"unreadable:{value}"


def _parse_pr_create(args: list[str], repo_default: str) -> PrRequest | None:
	"""Read head/base/title/repo from `gh pr create` arguments (None: dry run)."""
	request = PrRequest(repo_slug=repo_default)
	index = 0
	while index < len(args):
		token = args[index]
		index += 1
		if token == "--dry-run":
			return None
		if not token.startswith("-") or token in ("-", "--"):
			continue
		flag, value = token, None
		if token.startswith("--") and "=" in token:
			flag, value = token.split("=", 1)
		elif not token.startswith("--") and len(token) > 2 and token[:2] in _PR_CREATE_VALUE_FLAGS:
			flag, value = token[:2], token[2:]
		if flag not in _PR_CREATE_VALUE_FLAGS:
			continue
		if value is None:
			if index >= len(args):
				request.certain = False
				break
			value = args[index]
			index += 1
		role = _PR_CREATE_VALUE_FLAGS[flag]
		if role == "head":
			request.head = value
		elif role == "base":
			request.base = value
		elif role == "title":
			request.title = value
		elif role == "repo":
			request.repo_slug = _normalize_repo(value)
	return request


def _read_request_file(cwd: str, name: object) -> str | None:
	"""Text of a `--input` / `-F key=@file` request file, or None when unreadable.

	stdin (`-`) cannot be read by the guard, so it is unreadable too.
	"""
	if not isinstance(name, str) or not name or name == "-":
		return None
	path = os.path.join(cwd or os.getcwd(), os.path.expanduser(name))
	try:
		with open(path, "rb") as handle:
			data = handle.read(_MAX_REQUEST_FILE_BYTES + 1)
	except (OSError, ValueError):
		return None
	if len(data) > _MAX_REQUEST_FILE_BYTES:
		return None
	return data.decode("utf-8", "replace")


def _parse_gh_api(guard, args: list[str], repo_default: str, cwd: str = "") -> PrRequest | None:
	"""Return the PR a `gh api` call would create, or None.

	A head or base the guard cannot read literally (a request body or GraphQL
	query read from a file or stdin, GraphQL variables) sets `problem`, so the
	request is unmeasurable (ask/deny) instead of being measured against the
	current branch. Raises the sibling guard's `Unreadable` when the arguments
	cannot be parsed.
	"""
	parsed = guard.parse_gh_api_args(args)
	if parsed["method"] != "POST":
		return None
	endpoint = parsed["endpoints"][0]
	hostname = parsed.get("hostname")
	fields = {key: value for _role, key, value in parsed["fields"]}
	input_name = parsed.get("input")
	match = _PULLS_ENDPOINT_RE.match(endpoint)
	if match:
		owner, repo = match.group(1), match.group(2)
		if (owner, repo) in (("{owner}", "{repo}"), (":owner", ":repo")):
			slug = repo_default
		else:
			slug = _normalize_repo(f"{owner}/{repo}")
		if hostname and hostname != "github.com":
			slug = f"unreadable:{hostname}/{owner}/{repo}"
		request = PrRequest(
			repo_slug=slug,
			head=fields.get("head", ""),
			base=fields.get("base", ""),
			title=fields.get("title", ""),
			certain=input_name is None,
		)
		if input_name is not None:
			# With `--input`, the body (head, base, title) comes from the file.
			body_text = _read_request_file(cwd, input_name)
			try:
				body = json.loads(body_text) if body_text is not None else None
			except ValueError:
				body = None
			if isinstance(body, dict) and isinstance(body.get("head"), str) and body.get("head"):
				request.head = body["head"]
				request.base = body.get("base") if isinstance(body.get("base"), str) else ""
				request.title = body.get("title") if isinstance(body.get("title"), str) else ""
				request.certain = True
			else:
				request.problem = "the request body is read from a file or stdin the guard cannot read"
		return request
	if _GRAPHQL_ENDPOINT_RE.match(endpoint):
		texts = []
		# The query itself (the `query` field, or an `--input` body): head and
		# base are read only from it, so another field's text cannot supply them.
		query_texts = []
		file_unreadable = False
		for role, key, value in parsed["fields"]:
			value = str(value)
			if role == "field" and value.startswith("@"):
				file_text = _read_request_file(cwd, value[1:])
				if file_text is None:
					file_unreadable = True
					continue
				value = file_text
			texts.append(value)
			if key == "query":
				query_texts.append(value)
		if input_name is not None:
			file_text = _read_request_file(cwd, input_name)
			if file_text is None:
				file_unreadable = True
			else:
				texts.append(file_text)
				query_texts.append(file_text)
		text = " ".join(texts)
		if "createPullRequest" not in text:
			if file_unreadable:
				return PrRequest(
					repo_slug=repo_default,
					certain=False,
					problem="the GraphQL query is read from a file or stdin the guard cannot read",
				)
			return None
		# GitHub uses the literal written in the mutation; a same-named
		# `-f headRefName=` field the query never reads must not replace it. A
		# head or base given as a `$variable` is not resolved (unmeasurable), and
		# several different literals, or a literal plus a variable, conflict.
		query_text = " ".join(query_texts)
		found = {}
		conflicting = False
		for key, pattern in _GRAPHQL_FIELD_RES.items():
			literals = set(pattern.findall(query_text))
			variables = set(_GRAPHQL_VARIABLE_RES[key].findall(query_text))
			if key != "title" and (len(literals) > 1 or (literals and variables)):
				conflicting = True
			found[key] = next(iter(literals)) if len(literals) == 1 and not variables else ""
		request = PrRequest(
			repo_slug=repo_default,
			head=found["head"],
			base=found["base"],
			title=found["title"],
			certain=False,
		)
		if conflicting:
			request.problem = "the createPullRequest mutation names more than one head or base branch"
		elif not request.head or not request.base:
			request.problem = "the createPullRequest mutation does not name its head and base branches literally"
		return request
	return None


def _segment_assignments(tokens: list[str], command_index: int) -> dict[str, str]:
	assignments = {}
	for token in tokens[:command_index]:
		if _ASSIGNMENT_WORD_RE.match(token):
			key, value = token.split("=", 1)
			assignments[key] = value
	return assignments


def _split_leading_repo_flags(args: list[str]) -> tuple[list[str], str]:
	"""Drop `-R/--repo <value>` flags placed before the `pr create` words.

	`gh -R o/r pr create` and `gh pr -R o/r create` are both valid; returns the
	arguments without those flags and the last repo value seen ("" if none).
	"""
	words: list[str] = []
	repo = ""
	index = 0
	while index < len(args) and len(words) < 2:
		token = args[index]
		index += 1
		if token in _REPO_FLAGS:
			if index < len(args):
				repo = args[index]
				index += 1
			continue
		if token.startswith("--repo="):
			repo = token.split("=", 1)[1]
			continue
		if token.startswith("-R") and len(token) > 2:
			repo = token[2:]
			continue
		words.append(token)
	return words + args[index:], repo


_HIDDEN_CREATION_PROBLEM = "the command hands a PR creation to another program or shell text the guard cannot read"
_ROOT_TEXT_NUMBER = 1


def _directory_before(cd_events: list[tuple[int, str, int]], seq: int, text_number: int) -> tuple[str, str]:
	"""Where a call at `seq` in scanned text `text_number` runs: `(directory, problem)`.

	`directory` is "" when no directory change applies. A `cd` in the same text
	counts only when it comes earlier. Directory changes in other texts are
	subshells for a call in the top-level text, but for a call inside a command
	substitution their order is unknown, so that call is unmeasurable.
	"""
	if text_number != _ROOT_TEXT_NUMBER and any(cd_text != text_number for _seq, _dir, cd_text in cd_events):
		return "", "the command changes directory around a command substitution, so the guard cannot tell where the PR is created"
	earlier = [directory for cd_seq, directory, cd_text in cd_events if cd_text == text_number and cd_seq < seq]
	if earlier and ("" in earlier or len(set(earlier)) > 1):
		return "", "the command changes directory in a way the guard cannot follow"
	return (earlier[0] if earlier else ""), ""


def _punctuation_tokens(guard, text: str) -> list[str] | None:
	"""The unquoted shell-operator tokens of `text`, or None when quotes do not balance.

	Uses the `shell_segments` tokenizer settings, so operators are split the
	same way the segments are.
	"""
	lexer = shlex.shlex(text.replace("\\\n", ""), posix=True, punctuation_chars=guard._SHELL_PUNCTUATION_CHARS)
	lexer.commenters = ""
	lexer.whitespace = " \t\r"
	lexer.whitespace_split = True
	try:
		return [token for token in lexer if token and set(token) <= set(guard._SHELL_PUNCTUATION_CHARS)]
	except ValueError:
		return None


def _has_unquoted_paren(guard, text: str) -> bool:
	"""True when a `cd` in `text` may run in a subshell of its own.

	That is an unquoted `(` (a subshell, or an unquoted `$(...)`), a pipe
	(`|`, `|&`; every pipeline member is a subshell) or a background `&`.
	`&&`, `||` and the redirections `>&`, `&>`, `<&` do not count here.
	`shell_segments` flattens all of these into ordinary segments, so a `cd`
	inside them looks like a directory change for every later command in the
	same text. Unbalanced quotes count as True (fail closed).
	"""
	tokens = _punctuation_tokens(guard, text)
	if tokens is None:
		return True
	for token in tokens:
		if "(" in token:
			return True
		if _is_merged_separator(token) and token.startswith("&<"):
			return True
		if "|" in token and token != "||":
			return True
		if "&" in token and not set(token) & set("<>") and "&" in token.replace("&&", ""):
			return True
	return False


def _is_merged_separator(token: str) -> bool:
	"""True for `&<...` and `&&<...` / `&&>...` operator tokens.

	Bash reads them as a background `&` or `&&` followed by a redirect that
	starts the next command, but `shell_segments` drops the whole token as a
	redirect and merges the two commands into one segment.
	"""
	return set(token) <= set("<>&") and bool(set(token) & set("<>")) and token.startswith(("&&", "&<"))


# Compound-command words whose body may not run (or may run several times).
_CONDITIONAL_KEYWORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "case", "for", "select"})


def _has_conditional_flow(guard, text: str, segments: list[list[str]]) -> bool:
	"""True when a command in `text` may be skipped: `&&`, `||` or a compound command."""
	tokens = _punctuation_tokens(guard, text)
	if tokens is None or any("&&" in token or "||" in token for token in tokens):
		return True
	return any(segment and segment[0] in _CONDITIONAL_KEYWORDS for segment in segments)


def detect_bash_requests(command: str, cwd: str = "") -> list[PrRequest]:
	"""Return every PR a Bash command would create.

	A command the guard cannot read with certainty (unbalanced quotes, a PR
	creation handed to `bash -c`, `eval`, `xargs`, or an executor heredoc)
	adds one `PrRequest` whose `problem` makes it unmeasurable (ask/deny):
	its head and base are unknown, so measuring the current branch could miss
	an over-limit PR. `sudo`, `doas`, `timeout`, `nice` and `stdbuf` pass their
	words unchanged, so a `gh` word behind them is parsed as a direct call.
	"""
	if not _FAST_TRIGGER_RE.search(command):
		return []
	guard = _load_gh_api_guard()
	env_repo = os.environ.get("GH_REPO", "").strip()
	repo_default = _normalize_repo(env_repo) if env_repo else ""
	requests: list[PrRequest] = []
	uncertain = False
	# Directory changes and PR creations in segment order, per scanned text, so
	# a `cd` that runs after a creation does not move where that creation is
	# measured. Command-substitution bodies are scanned after their parent
	# text; `_directory_before` treats that unknown order as unmeasurable.
	segment_seq = 0
	cd_events: list[tuple[int, str, int]] = []  # (seq, resolved dir or "" when unreadable, text number)
	request_seqs: list[tuple[int, int]] = []  # (seq, text number)
	try:
		stripped, heredocs = guard.strip_heredoc_bodies(command)
	except Exception:  # noqa: BLE001 - unreadable, so unmeasurable
		return [PrRequest(repo_slug=repo_default, certain=False, problem=_HIDDEN_CREATION_PROBLEM)]
	for prefix, _quoted, body in heredocs:
		if _HIDDEN_CREATE_RE.search(body) and guard._EXECUTOR_BEFORE_HEREDOC_RE.search(prefix):
			uncertain = True
	# Bash looks a bare relative `cd` target up in CDPATH first (#6038, as in
	# pr_merge_status_guard.py). A CDPATH in the hook's environment, or one the
	# command mentions anywhere, makes such a target's destination unknown.
	cdpath_possible = bool(os.environ.get("CDPATH")) or "CDPATH" in command
	pending = [stripped]
	scanned = 0
	while pending and scanned < _MAX_SCANNED_TEXTS:
		text = pending.pop(0)
		scanned += 1
		text_number = scanned
		pending.extend(guard.substitution_bodies(text))
		try:
			segments = guard.shell_segments(text)
		except ValueError:
			uncertain = True
			continue
		# A `cd` in a subshell does not move the commands after the subshell,
		# but the flattened segments cannot show its scope: in such a text a
		# `cd` to another directory is not followed (unmeasurable), so a later
		# creation is never measured in the subshell's checkout.
		subshell_scope = _has_unquoted_paren(guard, text)
		# A `cd` that may not run (after `&&`/`||`, inside `if`/`case`/a loop)
		# is followed only when it is the text's first command, which always
		# runs; `cd sub && gh pr create` stays measurable.
		conditional_flow = _has_conditional_flow(guard, text, segments)
		# A merged `&<` / `&&<` hides the start of the next command from the
		# segments, so a PR creation in this text cannot be read reliably.
		punctuation = _punctuation_tokens(guard, text) or []
		if any(_is_merged_separator(token) for token in punctuation) and _HIDDEN_CREATE_RE.search(text):
			uncertain = True
		first_seq_of_text = segment_seq + 1
		for tokens in segments:
			segment_seq += 1
			index = guard._command_word_index(tokens)
			if index >= len(tokens):
				continue
			word = tokens[index]
			if os.path.basename(word) in _VERBATIM_EXECUTORS:
				# `timeout 60 gh pr create ...`: read the `gh` call itself, unless
				# another executor (`xargs`, `bash`) sits between them.
				for position in range(index + 1, len(tokens)):
					between = os.path.basename(tokens[position])
					if guard._is_gh(tokens[position]):
						index, word = position, tokens[position]
						break
					if between in guard._EXECUTOR_COMMANDS and between not in _VERBATIM_EXECUTORS:
						break
			if os.path.basename(word) in _DIRECTORY_CHANGE_WORDS:
				target = tokens[index + 1] if index + 1 < len(tokens) else ""
				cdpath_target = (
					cdpath_possible and not os.path.isabs(target) and target not in (".", "..")
					and not target.startswith(("./", "../"))
				)
				if word == "popd" or not target or target == "-" or any(ch in target for ch in "$`~") or cdpath_target:
					cd_events.append((segment_seq, "", text_number))
				else:
					resolved = os.path.realpath(os.path.join(cwd or os.getcwd(), target))
					elsewhere = resolved != os.path.realpath(cwd or os.getcwd())
					unsure = subshell_scope or (conditional_flow and segment_seq != first_seq_of_text)
					if not os.path.isdir(resolved) or not os.access(resolved, os.X_OK) or (elsewhere and unsure):
						resolved = ""
					cd_events.append((segment_seq, resolved, text_number))
				continue
			segment_repo = repo_default
			gh_repo = _segment_assignments(tokens, index).get("GH_REPO")
			if gh_repo:
				segment_repo = _normalize_repo(gh_repo)
			if guard._is_gh(word):
				rest = tokens[index + 1 :]
				pr_rest, flag_repo = _split_leading_repo_flags(rest)
				if len(pr_rest) >= 2 and pr_rest[0] == "pr" and pr_rest[1] in ("create", "new"):
					request = _parse_pr_create(pr_rest[2:], _normalize_repo(flag_repo) if flag_repo else segment_repo)
					if request is not None:
						requests.append(request)
						request_seqs.append((segment_seq, text_number))
				elif rest and rest[0] == "api":
					# `--input` / `-F query=@file` are read where gh reads them: in
					# the directory an earlier `cd` moved to.
					api_dir, _api_problem = _directory_before(cd_events, segment_seq, text_number)
					try:
						request = _parse_gh_api(guard, rest[1:], segment_repo, api_dir or cwd)
					except guard.Unreadable:
						if _HIDDEN_CREATE_RE.search(" ".join(rest)):
							uncertain = True
						continue
					if request is not None:
						requests.append(request)
						request_seqs.append((segment_seq, text_number))
				elif rest and ("$" in rest[0] or "`" in rest[0]):
					# `gh $SUB ...`: the subcommand word expands.
					uncertain = True
				continue
			# `eval cd x`, `source script`, `. script`, or a `cd` word later in the
			# segment (`function f { cd x; }`, `time -p cd x`) may change the
			# directory without being a `cd` command word: its destination is unknown.
			if os.path.basename(word) in _CURRENT_SHELL_RUNNERS or any(
				os.path.basename(later) in _DIRECTORY_CHANGE_WORDS for later in tokens[index + 1 :]
			):
				cd_events.append((segment_seq, "", text_number))
			executor = os.path.basename(word) in guard._EXECUTOR_COMMANDS or "$" in word or "`" in word
			# Match the joined words: `pr create` spans two tokens.
			if executor and _HIDDEN_CREATE_RE.search(" ".join(tokens[index + 1 :])):
				uncertain = True
	if pending:
		# The scan cap left substitution bodies unread; one of them may open a
		# PR, so the call is unmeasurable rather than silently allowed.
		uncertain = True
	if uncertain:
		for request in requests:
			request.certain = False
		# The hidden call's head, base and repository are unknown: unmeasurable.
		requests.append(PrRequest(repo_slug=repo_default, certain=False, problem=_HIDDEN_CREATION_PROBLEM))
		request_seqs.append((segment_seq + 1, _ROOT_TEXT_NUMBER))
	for request, (seq, text_number) in zip(requests, request_seqs):
		directory, problem = _directory_before(cd_events, seq, text_number)
		if problem:
			if not request.problem:
				request.problem = problem
		elif directory:
			request.cwd = directory
			request.cwd_from_command = True
	return requests


def detect_mcp_request(tool_input: object) -> PrRequest:
	"""Read the PR an MCP `create_pull_request` call would create."""
	if not isinstance(tool_input, dict):
		return PrRequest(certain=False)

	def text(key: str) -> str:
		value = tool_input.get(key)
		return value if isinstance(value, str) else ""

	owner, repo = text("owner"), text("repo")
	slug = _normalize_repo(f"{owner}/{repo}") if owner or repo else ""
	return PrRequest(repo_slug=slug, head=text("head"), base=text("base"), title=text("title"))


def detect_pr_creation(payload: dict, cwd: str = "") -> list[PrRequest]:
	"""Return the PRs the tool call would create (empty: not a PR creation)."""
	tool_name = payload.get("tool_name")
	if not isinstance(tool_name, str):
		return []
	tool_input = payload.get("tool_input")
	if tool_name == "Bash":
		command = tool_input.get("command") if isinstance(tool_input, dict) else None
		if not isinstance(command, str):
			return []
		return detect_bash_requests(command, cwd)
	if CREATE_PR_TOOL_PATTERN.search(tool_name):
		return [detect_mcp_request(tool_input)]
	return []


def _git(cwd: str, *args: str, ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
	try:
		proc = subprocess.run(
			["git", *args],
			cwd=cwd,
			capture_output=True,
			text=True,
			timeout=_GIT_TIMEOUT_SECONDS,
			check=False,
		)
	except subprocess.TimeoutExpired as exc:
		raise GitFailure(f"`git {args[0]}` timed out after {_GIT_TIMEOUT_SECONDS}s") from exc
	except (OSError, ValueError) as exc:
		raise GitFailure(f"`git {args[0]}` could not run ({exc})") from exc
	if proc.returncode not in ok_codes:
		detail = (proc.stderr or "").strip().splitlines()
		raise GitFailure(f"`git {args[0]}` failed: {_sanitize(detail[0] if detail else str(proc.returncode), 200)}")
	return proc


def _valid_ref(name: str) -> bool:
	return bool(_REF_RE.match(name)) and ".." not in name and not name.startswith(("-", "/")) and not name.endswith("/")


def _resolve(cwd: str, ref: str) -> str:
	proc = _git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok_codes=(0, 1, 128))
	return proc.stdout.strip() if proc.returncode == 0 else ""


def _new_env_vars(cwd: str, merge_base: str, diff_text: str) -> list[str]:
	"""Env var names read in added code that appear nowhere in the base tree.

	Added and context lines (removed lines left out) are joined per hunk, so a
	call wrapped over several lines (`os.getenv(\n    "X")`) is still read,
	also when only its argument line changed under an unchanged `os.getenv(`.
	Names read only from context lines exist in the base tree, so the base-tree
	check drops them. Every name is checked against the base tree, in batches
	of `_MAX_ENV_NAMES` names per `git grep`.
	"""
	blocks: list[str] = []
	current: list[str] = []
	for line in diff_text.splitlines():
		if line.startswith(("diff --git", "+++", "@@")):
			if current:
				blocks.append("\n".join(current))
				current = []
			continue
		if line.startswith(("+", " ")):
			current.append(line[1:])
	if current:
		blocks.append("\n".join(current))
	names: list[str] = []
	for block in blocks:
		for pattern in _ENV_VAR_RES:
			for name in pattern.findall(block):
				if name not in names:
					names.append(name)
	if not names:
		return []
	existing = set()
	for start in range(0, len(names), _MAX_ENV_NAMES):
		args = ["grep", "-h", "-o", "-I", "-F", "-w"]
		for name in names[start : start + _MAX_ENV_NAMES]:
			args.extend(["-e", name])
		args.extend([merge_base, "--"])
		proc = _git(cwd, *args, ok_codes=(0, 1))
		for line in proc.stdout.splitlines():
			# With a tree argument some git versions keep a `<tree>:` prefix even
			# with -h; keep only the trailing matched word.
			existing.add(line.rsplit(":", 1)[-1].strip())
	return [name for name in names if name not in existing]


def _changed_paths(cwd: str, merge_base: str, head_sha: str) -> list[str]:
	names_proc = _git(cwd, "diff", "--name-status", "-M", "-z", "--no-ext-diff", merge_base, head_sha)
	paths: list[str] = []
	tokens = names_proc.stdout.split("\0")
	index = 0
	while index < len(tokens):
		status = tokens[index]
		index += 1
		if not status:
			continue
		if status[0] in ("R", "C"):
			index += 1  # skip the old path; a rename counts once, by its new path
		if index < len(tokens):
			path = tokens[index]
			index += 1
			if path and path not in paths:
				paths.append(path)
	return paths


def measure_diff(cwd: str, request: PrRequest) -> Measurement | Unmeasurable:
	"""Measure the PR's diff locally. Raises GitFailure on a git error.

	A git error in the env-var step does not raise: it is recorded on the
	measurement (`env_check_error`) so the path verdict still stands.
	"""
	if request.problem:
		return Unmeasurable(request.problem)
	cwd = request.cwd or cwd
	try:
		_git(cwd, "rev-parse", "--git-dir")
	except GitFailure:
		if request.cwd_from_command:
			return Unmeasurable("the command changes into a directory that is not a git checkout")
		raise
	guard = _load_gh_api_guard()
	local_slug = guard.local_repo_slug(cwd)
	if request.repo_slug and request.repo_slug.lower() != local_slug.lower():
		shown = _sanitize(request.repo_slug, 120)
		return Unmeasurable(f"the PR targets `{shown}`, not this checkout's origin (`{local_slug or 'unknown'}`)")

	default_proc = _git(cwd, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", ok_codes=(0, 1, 128))
	default_branch = default_proc.stdout.strip() if default_proc.returncode == 0 else ""
	if default_branch.startswith("origin/"):
		default_branch = default_branch[len("origin/") :]
	if not default_branch or not _valid_ref(default_branch):
		default_branch = "main"

	if request.base and not _valid_ref(request.base):
		return Unmeasurable(f"the base branch `{_sanitize(request.base, 120)}` is not a plain branch name")
	# An explicit base must resolve itself: measuring against the default
	# branch instead could undercount the real PR diff.
	base_name = request.base or default_branch
	base_sha = _resolve(cwd, f"refs/remotes/origin/{base_name}") or _resolve(cwd, f"refs/heads/{base_name}")
	if not base_sha:
		if request.base:
			return Unmeasurable(f"the base branch `{_sanitize(request.base, 120)}` is not available locally")
		return Unmeasurable("the base branch is not available locally")

	head = request.head
	if ":" in head:
		head_owner, head = head.split(":", 1)
		if not local_slug or head_owner.lower() != local_slug.split("/", 1)[0].lower():
			return Unmeasurable(f"the head `{_sanitize(request.head, 120)}` is in another owner's fork")
	current_proc = _git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD", ok_codes=(0, 1, 128))
	current_branch = current_proc.stdout.strip() if current_proc.returncode == 0 else ""
	# Every commit set the PR may carry: the remote-tracking ref and the local
	# branch (or HEAD, which `gh pr create` pushes when no head is given). A
	# stale remote-tracking ref must not hide unpushed local commits.
	head_candidates: list[str] = []
	if head:
		if not _valid_ref(head):
			return Unmeasurable(f"the head branch `{_sanitize(head, 120)}` is not a plain branch name")
		head_candidates = [f"refs/remotes/origin/{head}", f"refs/heads/{head}"]
		if head == current_branch:
			head_candidates.append("HEAD")
		head_branch = head
	else:
		head_candidates = ["HEAD"]
		if current_branch and _valid_ref(current_branch):
			head_candidates.append(f"refs/remotes/origin/{current_branch}")
		head_branch = current_branch
	head_shas: list[str] = []
	for candidate in head_candidates:
		sha = _resolve(cwd, candidate)
		if sha and sha not in head_shas:
			head_shas.append(sha)
	if not head_shas:
		return Unmeasurable(f"the head branch `{_sanitize(head or 'HEAD', 120)}` cannot be resolved locally")

	paths: list[str] = []
	diffs: list[tuple[str, str]] = []
	for head_sha in head_shas:
		merge_proc = _git(cwd, "merge-base", base_sha, head_sha, ok_codes=(0, 1))
		merge_base = merge_proc.stdout.strip()
		if merge_proc.returncode != 0 or not merge_base:
			return Unmeasurable("the head and base branches share no history")
		diffs.append((merge_base, head_sha))
		for path in _changed_paths(cwd, merge_base, head_sha):
			if path not in paths:
				paths.append(path)
	measurement = Measurement(head_branch=head_branch, paths=paths)
	try:
		for merge_base, head_sha in diffs:
			# Context lines let `_new_env_vars` see an unchanged `os.getenv(` above
			# a changed argument line; paths are counted from `_changed_paths`.
			diff_proc = _git(cwd, "diff", f"-U{_ENV_DIFF_CONTEXT_LINES}", "--no-color", "--no-ext-diff", merge_base, head_sha)
			for name in _new_env_vars(cwd, merge_base, diff_proc.stdout):
				if name not in measurement.new_env_vars:
					measurement.new_env_vars.append(name)
	except GitFailure as exc:
		measurement.env_check_error = str(exc)
	return measurement


def counted_paths(paths: list[str]) -> list[str]:
	"""The changed paths that count toward the §31.A file limit."""
	return [path for path in paths if not any(pattern.search(path) for pattern in _UNCOUNTED_PATH_RES)]


def classify(measurement: Measurement, max_files: int) -> list[str]:
	"""Return the §31.A rules the change breaks; empty means small."""
	reasons: list[str] = []
	counted = counted_paths(measurement.paths)
	if len(counted) > max_files:
		reasons.append(f"{len(counted)} counted files changed; §31.A allows at most {max_files}")
	workflows = [path for path in measurement.paths if any(pattern.search(path) for pattern in _WORKFLOW_PATH_RES)]
	if workflows:
		reasons.append("changes a workflow: " + ", ".join(_sanitize(path, 200) for path in workflows[:_MAX_LISTED_FILES]))
	contracts = [path for path in measurement.paths if _CONTRACT_PATH_RE.search(path)]
	if contracts:
		reasons.append("changes a DB contract: " + ", ".join(_sanitize(path, 200) for path in contracts[:_MAX_LISTED_FILES]))
	if measurement.new_env_vars:
		reasons.append("adds a new env var: " + ", ".join(measurement.new_env_vars[:_MAX_LISTED_FILES]))
	return reasons


def write_plan_exempt(measurement: Measurement) -> bool:
	"""A `/write-plan` plan PR: the head name and a plans-only diff.

	The branch name alone is not enough: the session picks it, so a name-only
	exemption would be an unlock the session can produce itself.
	"""
	if not measurement.head_branch.startswith(_WRITE_PLAN_HEAD_PREFIX) or not measurement.paths:
		return False
	return all(path.startswith("docs/plans/") or _FRAGMENT_PATH_RE.match(path) for path in measurement.paths)


def _reason_text(request: PrRequest, rules: list[str], counted: list[str], decision: str, mode: object) -> str:
	title = _sanitize(request.title, _MAX_TITLE_CHARS) or "(untitled)"
	lines = [
		"PR size guard (CLAUDE.md §31.A): this pull request is larger than a §31.A small fix, "
		"so the session must not open it on its own.",
		f"PR title: {title}",
		"Triggering rules:",
	]
	lines.extend(f"- {rule}" for rule in rules)
	if not request.certain:
		lines.append("(The guard could not read the whole call with certainty.)")
	if counted:
		lines.append(f"Counted files ({len(counted)}):")
		lines.extend(f"- {_sanitize(path, 200)}" for path in counted[:_MAX_LISTED_FILES])
		if len(counted) > _MAX_LISTED_FILES:
			lines.append(f"… and {len(counted) - _MAX_LISTED_FILES} more")
	lines.append(
		"Follow CLAUDE.md §31.B: write the plan, get the owner's go, open an `ai:engine-claude` issue. "
		"Only the owner can allow this PR, by approving this prompt."
	)
	if decision == DECISION_DENY:
		shown_mode = _sanitize(mode, 40) if isinstance(mode, str) and mode else "unknown"
		lines.append(
			f"No person can answer a permission prompt in this permission mode ({shown_mode}), so the guard "
			"denied the call. The owner must switch the session to Manual or Auto mode to approve it. "
			"Do not route around .claude/hooks/pr_size_guard.py."
		)
	return "\n".join(lines)


def evaluate(payload: dict) -> tuple[str | None, str]:
	"""Decide the hook outcome for one PreToolUse payload.

	Returns `(decision, reason)`: `(None, "")` allows silently, `"ask"` sends
	the call to the person's permission prompt, `"deny"` blocks it. Raises
	GuardSkipped when the guard cannot evaluate (fail open in `main`).
	"""
	cwd = payload.get("cwd")
	if not isinstance(cwd, str) or not os.path.isdir(cwd):
		cwd = os.getcwd()
	requests = detect_pr_creation(payload, cwd)
	if not requests:
		return None, ""
	max_files = _max_files()
	mode = payload.get("permission_mode")
	decision = DECISION_ASK if isinstance(mode, str) and mode in ASK_PERMISSION_MODES else DECISION_DENY
	# Every PR in the call is evaluated and every over-limit one is named:
	# approving the prompt runs the whole tool call, so the owner must see each
	# PR it would open. A skip (git failure) on one PR never hides another
	# PR's over-limit verdict; it fails open only when nothing is over.
	reasons: list[str] = []
	skipped = ""
	for request in requests:
		try:
			result = measure_diff(cwd, request)
		except GuardSkipped as exc:
			skipped = skipped or str(exc)
			continue
		if isinstance(result, Unmeasurable):
			rules = [f"the guard could not measure this PR: {result.reason}"]
			reasons.append(_reason_text(request, rules, [], decision, mode))
			continue
		if write_plan_exempt(result):
			continue
		rules = classify(result, max_files)
		if rules:
			if result.env_check_error:
				rules.append(f"new env vars were not checked: {_sanitize(result.env_check_error, 200)}")
			reasons.append(_reason_text(request, rules, counted_paths(result.paths), decision, mode))
		elif result.env_check_error:
			skipped = skipped or result.env_check_error
	if reasons:
		if len(requests) > 1:
			reasons.append(
				f"This tool call opens {len(requests)} pull requests; approving it allows every one of them. "
				"Open each pull request in its own call."
			)
		return decision, "\n\n".join(reasons)
	if skipped:
		raise GuardSkipped(skipped)
	return None, ""


def _warn(reason: str) -> None:
	"""Emit a non-blocking warning to the user and allow the call."""
	print(json.dumps({"systemMessage": f"PR size guard skipped: {reason}"}))


def _emit_ask(reason: str) -> None:
	print(
		json.dumps(
			{
				"hookSpecificOutput": {
					"hookEventName": "PreToolUse",
					"permissionDecision": DECISION_ASK,
					"permissionDecisionReason": reason,
					"additionalContext": reason,
				}
			}
		)
	)


def main() -> int:
	try:
		raw = sys.stdin.read()
	except (OSError, ValueError):
		_warn("could not read the hook payload")
		return 0
	try:
		payload = json.loads(raw) if raw.strip() else {}
	except ValueError:
		_warn("hook payload is not valid JSON")
		return 0
	if not isinstance(payload, dict):
		_warn("hook payload is not a JSON object")
		return 0

	try:
		decision, reason = evaluate(payload)
	except GuardSkipped as exc:
		_warn(str(exc))
		return 0
	except Exception as exc:  # noqa: BLE001 - the guard must never break the session
		_warn(f"internal error ({exc})")
		return 0

	if decision == DECISION_ASK:
		_emit_ask(reason)
		return 0
	if decision == DECISION_DENY:
		print(reason, file=sys.stderr)
		return 2
	return 0


if __name__ == "__main__":
	sys.exit(main())
