#!/usr/bin/env bash
# Validate the output of the AI conflict-resolver step before committing.
#
# Enforces four invariants on the resolver's edits:
#
#   1. Touched-set ⊆ conflicted-set.  The resolver may only modify files
#      that contained merge conflicts (paths from `git ls-files --unmerged`
#      taken before the resolver ran).  Any edit outside that set is
#      treated as a hallucination — the resolver inventing new code under
#      the guise of "merge resolution" — and the run aborts.
#
#   2. Per-file syntax sanity.  For every modified .sh, run `bash -n`.
#      For every modified .py, run `python3 -m py_compile`.  Catches
#      truncated heredocs, missing fi/done, etc., before they reach a
#      consumer repo.
#
#      Duplicate top-level definitions (#10422): a touched .py or .sh file
#      that passed the syntax check must not define the same top-level name
#      twice (Python: `def`, `async def`, `class` directly in the module
#      body; Bash: `name()` / `function name` at column 0, outside heredoc
#      bodies; `@overload` and singledispatch `@<f>.register` functions are
#      not counted).  PR #9442 kept
#      both sides' copies of `_base_deletion_superseding_commit`; the later
#      one silently replaced the earlier one and the tests of the other side
#      failed for hours.  A name already defined twice on a merge parent
#      (HEAD or MERGE_HEAD) is ignored; an unreadable parent gives no
#      exemption (fail closed).  Each rejected file logs
#      `RESOLVER_DUPLICATE_DEFINITION reason=duplicate_definition file=...
#      names=... parents=...` plus one `::error::` line.  Switch:
#      RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED (default `true`; only
#      `false`, any case, skips this check).
#
#      Stacked near-copy lines (#12884): a touched document (*.md, *.txt,
#      *.rst outside .github/, .ai/, .claude/, prompts/, agents.d/,
#      changelog.d/, not a root dotfile, not agents.md / AGENTS.md) or prompt
#      file (prompts/*.txt|md, prompts/_templates/*.txt|md) must not hold two
#      lines of 200 characters or more, adjacent or separated only by blank
#      lines, whose words are near copies (difflib ratio >= 0.9) unless a merge
#      parent (HEAD or MERGE_HEAD) holds both lines.  PR #12778 kept both
#      wordings of one long prompt line.  Each rejected file logs
#      `RESOLVER_STACKED_LINE reason=stacked_line file=... line=...`; an
#      error inside the check logs reason=stacked_line_check_error and
#      rejects (fail closed).  No switch.
#
#   3. Workflow → script reference integrity.  For every modified
#      .github/workflows/*.yml file, invoke check_workflow_script_refs.py
#      to verify all script paths it references exist in scripts/.  This
#      is what would have caught the build_repo_overview.sh /
#      protected_paths.txt hallucination on PR #912.
#
#   4. No conflicted path left behind.  A conflicted path the resolver did
#      not touch that is still unmerged in the index fails here, named with
#      its index stages (PR #6844: a modify/delete fragment).
#
# Exit code 0 on success.  Exit code 1 with a diagnostic on the first
# failure — the caller (review_autofix.yml) treats this as a hard error
# and skips the [ai-merge-resolve] commit.
#
# Usage:
#   check_resolver_diff.sh \
#     --conflicted-set <path> \
#     --touched-set    <path> \
#     [--repo-root     <path>] \
#     [--extra-allowed-file <repo-relative path>]... \
#     [--stacked-lines-only]
#
# --extra-allowed-file (repeatable) adds a path invariant 1 accepts besides
# the conflicted set: the pre-push gate's affected tests and companions, so
# its one test-repair turn on a resolution can pass the subset check. Values
# that are absolute, contain a `..` segment or control characters are ignored
# with a warning. Invariants 2-4 are unchanged, and invariant 4 still uses the
# conflicted set only. Without the flag the script behaves as before.
#
# --stacked-lines-only (issue #12912) runs only the stacked near-copy line
# check (2c) on the touched set and exits with its verdict (0 pass, 1 stacked
# pair found); invariants 1, 2, 2b, 3 and 4 are skipped.  The resolver loop
# uses it after each attempt so a stacked pair is retried instead of aborting
# the run after the loop.  Without the flag the script behaves as before.
#
# All paths are interpreted as relative to --repo-root (default: $PWD).
# Paths starting with "/" are treated as absolute.

set -euo pipefail

CONFLICTED_SET=""
TOUCHED_SET=""
REPO_ROOT="${PWD}"
EXTRA_ALLOWED=()
STACKED_LINES_ONLY=0

while [ "$#" -gt 0 ]; do
	case "$1" in
		--conflicted-set)
			CONFLICTED_SET="$2"; shift 2 ;;
		--touched-set)
			TOUCHED_SET="$2"; shift 2 ;;
		--repo-root)
			REPO_ROOT="$2"; shift 2 ;;
		--extra-allowed-file)
			if [ "$#" -lt 2 ]; then
				echo "::error::check_resolver_diff.sh: --extra-allowed-file needs a value" >&2
				exit 2
			fi
			extra_path="$2"
			if [ -z "${extra_path}" ] || [[ "${extra_path}" == /* ]] || [[ "/${extra_path}/" == */../* ]] || \
				[[ "${extra_path}" =~ [[:cntrl:]] ]]; then
				echo "::warning::check_resolver_diff.sh: ignoring unsafe --extra-allowed-file value" >&2
			else
				EXTRA_ALLOWED+=("${extra_path}")
			fi
			shift 2 ;;
		--stacked-lines-only)
			STACKED_LINES_ONLY=1; shift ;;
		-h|--help)
			sed -n '2,81p' "$0"; exit 0 ;;
		*)
			echo "::error::check_resolver_diff.sh: unknown argument: $1" >&2
			exit 2 ;;
	esac
done

if [ -z "${CONFLICTED_SET}" ] || [ -z "${TOUCHED_SET}" ]; then
	echo "::error::check_resolver_diff.sh: --conflicted-set and --touched-set are required" >&2
	exit 2
fi

if ! REPO_ROOT="$(cd "${REPO_ROOT}" 2>/dev/null && pwd)"; then
	echo "::error::check_resolver_diff.sh: repo-root directory not found: ${REPO_ROOT}" >&2
	exit 2
fi

resolve_path() {
	local path="$1"
	if [[ "${path}" == /* ]]; then
		printf '%s\n' "${path}"
	else
		printf '%s\n' "${REPO_ROOT}/${path}"
	fi
}

CONFLICTED_SET="$(resolve_path "${CONFLICTED_SET}")"
TOUCHED_SET="$(resolve_path "${TOUCHED_SET}")"

if [ ! -f "${CONFLICTED_SET}" ]; then
	echo "::error::check_resolver_diff.sh: conflicted-set file not found: ${CONFLICTED_SET}" >&2
	exit 2
fi
if [ ! -f "${TOUCHED_SET}" ]; then
	echo "::error::check_resolver_diff.sh: touched-set file not found: ${TOUCHED_SET}" >&2
	exit 2
fi

cd "${REPO_ROOT}"

# Sort+dedupe both sets in place so comm sees consistent ordering.
sort -u -o "${CONFLICTED_SET}" "${CONFLICTED_SET}"
sort -u -o "${TOUCHED_SET}"    "${TOUCHED_SET}"

touched_count="$(wc -l < "${TOUCHED_SET}" | tr -d '[:space:]')"
conflicted_count="$(wc -l < "${CONFLICTED_SET}" | tr -d '[:space:]')"
echo "check_resolver_diff: touched=${touched_count} conflicted=${conflicted_count}"

# Invariant 2c helpers (defined here so --stacked-lines-only can run them
# before the other invariants; the default run calls the gate at 2c below).
# Same path rules as the additive pre-pass in review_conflict_prepare.sh
# (_conflict_prepare_additive_kind): prints `doc`, `prompt` or nothing.
_resolver_stacked_line_kind()
{
	local stacked_kind_path="$1" stacked_kind_base="${1##*/}"
	case "${stacked_kind_path}" in
		prompts/.*|prompts/_templates/.*|prompts/_templates/*/*) return 0 ;;
		prompts/_templates/*.txt|prompts/_templates/*.md) echo prompt; return 0 ;;
		prompts/*/*) return 0 ;;
		prompts/*.txt|prompts/*.md) echo prompt; return 0 ;;
		.github/*|.ai/*|.claude/*|prompts/*|agents.d/*|changelog.d/*|agents.md|AGENTS.md|*/../*|../*) return 0 ;;
	esac
	case "${stacked_kind_path}" in
		*/*) ;;
		.*) return 0 ;;
	esac
	case "${stacked_kind_base}" in
		*.md|*.txt|*.rst) echo doc ;;
	esac
	return 0
}

# _resolver_stacked_scan <resolved-file> [parent-file...]
#   Reads only; never executes the content.  Exit 0: no stacked pair.
#   Exit 1: 1-based line number of the first stacked line on stdout.
#   Any other exit (internal error, a near-copy pair too long to compare):
#   check error.  Bytes that are not UTF-8 are kept (surrogateescape).
_resolver_stacked_scan()
{
	PYTHONDONTWRITEBYTECODE=1 python3 - "$@" <<'PY'
import collections
import difflib
import sys

MIN_CHARS = 200
MIN_RATIO = 0.9
# Bounds the quadratic SequenceMatcher.ratio() cost; a pair that passes the
# linear quick ratios with more words than this is a check error (fail closed).
MAX_WORDS = 5000


def bare_lines(path):
	with open(path, "rb") as fh:
		text = fh.read().decode("utf-8", "surrogateescape")
	return [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]


def near_copy(a, b):
	a_words, b_words = a.split(), b.split()
	sm = difflib.SequenceMatcher(None, a_words, b_words, autojunk=False)
	if sm.real_quick_ratio() < MIN_RATIO or sm.quick_ratio() < MIN_RATIO:
		return False
	if max(len(a_words), len(b_words)) > MAX_WORDS:
		raise ValueError("near-copy pair too long to compare")
	return sm.ratio() >= MIN_RATIO


def main():
	lines = bare_lines(sys.argv[1])
	parents = []
	for parent in sys.argv[2:]:
		try:
			# Counts, not a set: a line stacked on an exact copy of itself is
			# exempt only when the parent holds it twice.
			parents.append(collections.Counter(bare_lines(parent)))
		except Exception:
			# An unreadable parent gives no exemption.
			continue
	count = len(lines)
	for i in range(count):
		first = lines[i]
		if len(first) < MIN_CHARS or first.strip() == "":
			continue
		j = i + 1
		while j < count and lines[j].strip() == "":
			j += 1
		if j >= count:
			continue
		second = lines[j]
		if len(second) < MIN_CHARS:
			continue
		# Parent exemption first, so a pair a parent already holds is never
		# compared (and never hits the MAX_WORDS check error).
		need = 2 if first == second else 1
		if any(seen[first] >= need and seen[second] >= 1 for seen in parents):
			continue
		if not near_copy(first, second):
			continue
		print(i + 1)
		return 1
	return 0


try:
	sys.exit(main())
except SystemExit:
	raise
except BaseException:
	sys.exit(3)
PY
}

# _resolver_stacked_gate: scan the touched doc and prompt files (invariant 2c).
# Prints the RESOLVER_STACKED_LINE / ::error:: lines on stderr and returns 1
# when any file holds a stacked near-copy pair, 0 otherwise.  Shared by the
# default run and --stacked-lines-only (issue #12912).
_resolver_stacked_gate()
{
	stacked_candidates=()
	while IFS= read -r touched; do
		[ -z "${touched}" ] && continue
		if [ ! -f "${touched}" ] || [ -L "${touched}" ]; then
			continue
		fi
		[ -n "$(_resolver_stacked_line_kind "${touched}")" ] || continue
		stacked_candidates+=("${touched}")
	done < "${TOUCHED_SET}"

	if [ "${#stacked_candidates[@]}" -gt 0 ]; then
		stacked_have_merge_head=0
		if git rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1; then
			stacked_have_merge_head=1
		fi
		# errexit is off here (the gate is called on the left of `||`): fail closed.
		stacked_tmpdir="$(mktemp -d)" || { echo "::error::Stacked-line check could not create a temp dir; rejecting the resolution." >&2; return 1; }
		trap 'rm -rf "${stacked_tmpdir}"' EXIT
		stacked_failed=0
		for candidate in "${stacked_candidates[@]}"; do
			stacked_parents=()
			if git cat-file blob "HEAD:./${candidate}" > "${stacked_tmpdir}/head" 2>/dev/null; then
				stacked_parents+=("${stacked_tmpdir}/head")
			else
				rm -f "${stacked_tmpdir}/head"
			fi
			if [ "${stacked_have_merge_head}" = "1" ] && \
				git cat-file blob "MERGE_HEAD:./${candidate}" > "${stacked_tmpdir}/merge_head" 2>/dev/null; then
				stacked_parents+=("${stacked_tmpdir}/merge_head")
			else
				rm -f "${stacked_tmpdir}/merge_head"
			fi
			stacked_rc=0
			stacked_line="$(_resolver_stacked_scan "${candidate}" ${stacked_parents[@]+"${stacked_parents[@]}"})" || stacked_rc=$?
			rm -f "${stacked_tmpdir}/head" "${stacked_tmpdir}/merge_head"
			if [ "${stacked_rc}" -eq 0 ]; then
				continue
			fi
			stacked_failed=$((stacked_failed + 1))
			if [ "${stacked_rc}" -eq 1 ] && [[ "${stacked_line}" =~ ^[0-9]+$ ]]; then
				echo "RESOLVER_STACKED_LINE reason=stacked_line file=${candidate} line=${stacked_line}" >&2
				echo "::error::Conflict resolver stacked two near-identical long lines in ${candidate} (line ${stacked_line}); write one line that carries both sides' edits." >&2
			else
				echo "RESOLVER_STACKED_LINE reason=stacked_line_check_error file=${candidate} line=0" >&2
				echo "::error::Stacked-line check failed for ${candidate} (internal error rc=${stacked_rc}); rejecting the resolution." >&2
			fi
		done
		rm -rf "${stacked_tmpdir}"
		trap - EXIT
		if [ "${stacked_failed}" -gt 0 ]; then
			echo "::error::${stacked_failed} touched file(s) hold stacked near-identical long lines. Aborting." >&2
			return 1
		fi
	fi
	return 0
}

if [ "${STACKED_LINES_ONLY}" = "1" ]; then
	stacked_only_rc=0
	_resolver_stacked_gate || stacked_only_rc=$?
	exit "${stacked_only_rc}"
fi

# ---------------------------------------------------------------------------
# (1) Touched ⊆ Conflicted
# ---------------------------------------------------------------------------
# `comm -23 a b` prints lines in a not in b.  A non-empty result means the
# resolver edited paths that did NOT contain merge conflicts.
if [ "${#EXTRA_ALLOWED[@]}" -gt 0 ]; then
	allowed_set="$(mktemp)"
	{ cat "${CONFLICTED_SET}"; printf '%s\n' "${EXTRA_ALLOWED[@]}"; } | sort -u > "${allowed_set}"
	out_of_conflict="$(comm -23 "${TOUCHED_SET}" "${allowed_set}" || true)"
	rm -f "${allowed_set}"
else
	out_of_conflict="$(comm -23 "${TOUCHED_SET}" "${CONFLICTED_SET}" || true)"
fi
if [ -n "${out_of_conflict}" ]; then
	echo "::error::Conflict resolver edited files outside the conflicted set:" >&2
	while IFS= read -r path; do
		printf '  - %s\n' "${path}" >&2
	done <<< "${out_of_conflict}"
	echo "::error::This usually indicates a hallucinated merge resolution. Aborting." >&2
	exit 1
fi

# ---------------------------------------------------------------------------
# (2) Per-file syntax sanity
# ---------------------------------------------------------------------------
# Read touched paths line-by-line (preserves whitespace) and run language-
# appropriate syntax checks.  Skip files the resolver deleted.
syntax_failed=0
# Files that passed `bash -n` / `py_compile` and are not symlinks; the
# duplicate-definition check below scans only these (#10422).
dupdef_candidates=()
while IFS= read -r touched; do
	[ -z "${touched}" ] && continue
	[ -e "${touched}" ] || continue
	case "${touched}" in
		*.sh)
			if ! bash -n -- "${touched}" 2>&1; then
				echo "::error::bash -n failed for ${touched}" >&2
				syntax_failed=$((syntax_failed + 1))
			elif [ ! -L "${touched}" ] && [ -f "${touched}" ]; then
				dupdef_candidates+=("${touched}")
			fi
			;;
		*.py)
			if ! PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile "${touched}" 2>&1; then
				echo "::error::py_compile failed for ${touched}" >&2
				syntax_failed=$((syntax_failed + 1))
			elif [ ! -L "${touched}" ] && [ -f "${touched}" ]; then
				dupdef_candidates+=("${touched}")
			fi
			;;
		*.json)
			if ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" "${touched}" 2>&1; then
				echo "::error::JSON parse failed for ${touched}" >&2
				syntax_failed=$((syntax_failed + 1))
			fi
			;;
	esac
done < "${TOUCHED_SET}"

if [ "${syntax_failed}" -gt 0 ]; then
	echo "::error::${syntax_failed} touched file(s) failed syntax check. Aborting." >&2
	exit 1
fi

# ---------------------------------------------------------------------------
# (2b) Duplicate top-level definitions (#10422)
# ---------------------------------------------------------------------------
# A resolution that keeps both sides' copies of the same function compiles
# and passes provenance, but the later definition silently replaces the
# earlier one (PR #9442, resolver commit 816b34c8242).  Reject a duplicate
# the resolution introduced; a duplicate already present on HEAD or
# MERGE_HEAD is ignored so existing consumer code is not blocked.
#
# _resolver_dupdef_scan <py|sh> <resolved-file> [parent-file...]
#   Parses only (ast.parse / line regex); never executes the content.
#   Exit 0: no new duplicates.  Exit 1: names on stdout (comma-separated,
#   capped at 20 plus ",+N more").  Any other exit: internal error.
_resolver_dupdef_scan() {
	PYTHONDONTWRITEBYTECODE=1 python3 - "$@" <<'PY'
import ast
import re
import sys

SH_DEF = re.compile(
	r"^(?:function[ \t]+([A-Za-z_][A-Za-z0-9_:.-]*)(?:[ \t]*\(\))?"
	r"|([A-Za-z_][A-Za-z0-9_:.-]*)[ \t]*\(\))"
	r"[ \t]*(?:\{.*|\(.*|#.*)?$"
)


# `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"`, `<<\WORD`; not `<<<`.
HEREDOC_START = re.compile(
	r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][A-Za-z0-9_.-]*))"
)

# One left-to-right pass over a line: a heredoc opener (groups 1-4), or a span
# that cannot open one and is consumed whole (escaped character, quoted
# string, `$(( ))` / `(( ))` arithmetic, trailing comment), so a `<<WORD`
# inside `grep '<<EOF' f` or `$((1<<EOF))` queues no delimiter.  A comment
# starts at a `#` after line start, a blank or a control-operator character
# (`;`, `&`, `|`, `(`, `)`), as in `true;# <<EOF`.
# Arithmetic bodies may nest balanced parentheses up to ARITH_DEPTH levels,
# so `$(( ((a)+(1<<EOF)) ))` is consumed whole too.
ARITH_DEPTH = 8
ARITH_BODY = r"[^()]"
for _ in range(ARITH_DEPTH):
	ARITH_BODY = r"(?:[^()]|\(" + ARITH_BODY + r"*\))"
SH_TOKEN = re.compile(
	HEREDOC_START.pattern
	+ r"|\\."
	+ r"|'[^']*'"
	+ r"|\"(?:[^\"\\]|\\.)*\""
	+ r"|\$?\(\(" + ARITH_BODY + r"*\)\)"
	+ r"|(?<![^ \t;&|()])#.*"
)
# Resolved file only: a quote still open at the end of a line (groups 5-6)
# continues on the next lines, and no `<<WORD` inside it opens a heredoc, so
# a multi-line `x="... <<EOF ..."` cannot swallow the definitions before a
# later real `cat <<EOF ... EOF`.  A misread quote can only hide a heredoc
# opener, which counts more lines (fail closed); parent copies keep the
# plain scan so they never gain an exemption from it.
SH_TOKEN_OPEN = re.compile(SH_TOKEN.pattern + r"|(?:(')[^']*|(\")(?:[^\"\\]|\\.)*\\?)$")
QUOTE_END = {"'": re.compile(r"[^']*'"), '"': re.compile(r"(?:[^\"\\]|\\.)*\"")}


def sh_names(text, resolved):
	"""Column-0 function names outside heredoc bodies.

	A heredoc that never meets its delimiter was probably misdetected (for
	example `$((a<<b))`): the resolved file counts those lines again (fail
	closed), a parent copy does not (no exemption from them).
	"""
	names = []
	queue = []
	body = []
	quote = None
	tokens = SH_TOKEN_OPEN if resolved else SH_TOKEN
	for raw in text.splitlines():
		line = raw.rstrip("\r")
		if queue:
			strip_tabs, word = queue[0]
			if (line.lstrip("\t") if strip_tabs else line) == word:
				queue.pop(0)
				body = []
			else:
				body.append(line)
			continue
		match = SH_DEF.match(line)
		if match:
			names.append(match.group(1) or match.group(2))
		rest = line
		if quote:
			close = QUOTE_END[quote].match(line)
			if not close:
				continue
			rest = line[close.end():]
			quote = None
		elif line.lstrip().startswith("#"):
			continue
		for start in tokens.finditer(rest):
			if start.group(1) is not None:
				queue.append((start.group(1) == "-", start.group(2) or start.group(3) or start.group(4)))
			elif resolved and (start.group(5) or start.group(6)):
				quote = start.group(5) or start.group(6)
	if queue and resolved:
		names.extend(m.group(1) or m.group(2) for m in map(SH_DEF.match, body) if m)
	return names


def import_aliases(tree, modules, name):
	"""Local names bound to `<module>.<name>` by top-level imports: `name`
	itself plus `from <module> import <name> as x` aliases, and the module
	names plus `import <module> as m` aliases."""
	names = {name}
	mods = set(modules)
	for node in tree.body:
		if isinstance(node, ast.ImportFrom) and node.module in modules:
			names.update(alias.asname or alias.name for alias in node.names if alias.name == name)
		elif isinstance(node, ast.Import):
			mods.update(alias.asname for alias in node.names if alias.name in modules and alias.asname)
	return names, mods


def is_singledispatch(expr, local=("singledispatch",)):
	target = expr.func if isinstance(expr, ast.Call) else expr
	if isinstance(target, ast.Attribute):
		return target.attr == "singledispatch"
	return getattr(target, "id", None) in local


def dispatchers(tree):
	"""Top-level names `@<f>.register` may extend: singledispatch functions
	defined or assigned in this module, and names bound by `from ... import`
	(an imported singledispatch function).  `import mod` names (for example
	`atexit`) are not included, so `@atexit.register` duplicates still count.
	"""
	names = set()
	local, _ = import_aliases(tree, ("functools",), "singledispatch")
	for node in tree.body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			if any(is_singledispatch(deco, local) for deco in node.decorator_list):
				names.add(node.name)
		elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and is_singledispatch(node.value, local):
			names.update(t.id for t in node.targets if isinstance(t, ast.Name))
		elif isinstance(node, ast.ImportFrom):
			names.update(alias.asname or alias.name for alias in node.names)
	return names


def repeatable(node, dispatch, overloads=(("overload",), ("typing", "typing_extensions"))):
	"""`@overload` / `@typing.overload` stubs (including import aliases such as
	`@t.overload` or `@ov`) and singledispatch `@<f>.register` functions repeat
	a name on purpose; other registrars do not."""
	overload_names, overload_mods = overloads
	for deco in node.decorator_list:
		target = deco.func if isinstance(deco, ast.Call) else deco
		if isinstance(target, ast.Name) and target.id in overload_names:
			return True
		if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
			if target.attr == "overload" and target.value.id in overload_mods:
				return True
			if target.attr == "register" and target.value.id in dispatch:
				return True
	return False


def counts(mode, path, resolved=False):
	with open(path, "rb") as fh:
		data = fh.read()
	order = []
	seen = {}
	if mode == "py":
		tree = ast.parse(data, filename=path)
		dispatch = dispatchers(tree)
		overloads = import_aliases(tree, ("typing", "typing_extensions"), "overload")
		names = [
			node.name
			for node in tree.body
			if isinstance(node, ast.ClassDef)
			or (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not repeatable(node, dispatch, overloads))
		]
	else:
		names = sh_names(data.decode("utf-8", errors="replace"), resolved)
	for name in names:
		if name not in seen:
			order.append(name)
			seen[name] = 0
		seen[name] += 1
	return order, seen


def main():
	mode = sys.argv[1]
	if mode not in ("py", "sh"):
		return 2
	order, seen = counts(mode, sys.argv[2], resolved=True)
	exempt = set()
	for parent in sys.argv[3:]:
		try:
			_, parent_seen = counts(mode, parent)
		except Exception:
			# An unreadable or unparseable parent gives no exemption.
			continue
		exempt.update(name for name, n in parent_seen.items() if n >= 2)
	dups = [name for name in order if seen[name] >= 2 and name not in exempt]
	if not dups:
		return 0
	shown = ",".join(dups[:20])
	if len(dups) > 20:
		shown += ",+%d more" % (len(dups) - 20)
	print(shown)
	return 1


try:
	sys.exit(main())
except SystemExit:
	raise
except BaseException:
	sys.exit(3)
PY
}

dupdef_switch_raw="${RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED:-true}"
dupdef_switch="$(printf '%s' "${dupdef_switch_raw}" | tr '[:upper:]' '[:lower:]')"
if [ "${dupdef_switch}" = "false" ]; then
	echo "RESOLVER_DUPLICATE_DEFINITION outcome=disabled"
elif [ "${#dupdef_candidates[@]}" -gt 0 ]; then
	if [ "${dupdef_switch}" != "true" ]; then
		# Safety gate: a typo keeps the check on.
		echo "::warning::check_resolver_diff.sh: RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED is neither true nor false; keeping the duplicate-definition check on" >&2
	fi
	dupdef_have_merge_head=0
	if git rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1; then
		dupdef_have_merge_head=1
	fi
	dupdef_tmpdir="$(mktemp -d)"
	trap 'rm -rf "${dupdef_tmpdir}"' EXIT
	dupdef_failed=0
	for candidate in "${dupdef_candidates[@]}"; do
		case "${candidate}" in
			*.py) dupdef_mode="py" ;;
			*) dupdef_mode="sh" ;;
		esac
		dupdef_parents=()
		dupdef_parent_labels=""
		if git cat-file blob "HEAD:./${candidate}" > "${dupdef_tmpdir}/head" 2>/dev/null; then
			dupdef_parents+=("${dupdef_tmpdir}/head")
			dupdef_parent_labels="head"
		else
			rm -f "${dupdef_tmpdir}/head"
		fi
		if [ "${dupdef_have_merge_head}" = "1" ] && \
			git cat-file blob "MERGE_HEAD:./${candidate}" > "${dupdef_tmpdir}/merge_head" 2>/dev/null; then
			dupdef_parents+=("${dupdef_tmpdir}/merge_head")
			dupdef_parent_labels="${dupdef_parent_labels:+${dupdef_parent_labels},}merge_head"
		else
			rm -f "${dupdef_tmpdir}/merge_head"
		fi
		[ -n "${dupdef_parent_labels}" ] || dupdef_parent_labels="none"
		dupdef_rc=0
		dupdef_names="$(_resolver_dupdef_scan "${dupdef_mode}" "${candidate}" ${dupdef_parents[@]+"${dupdef_parents[@]}"})" || dupdef_rc=$?
		rm -f "${dupdef_tmpdir}/head" "${dupdef_tmpdir}/merge_head"
		if [ "${dupdef_rc}" -eq 0 ]; then
			continue
		fi
		dupdef_failed=$((dupdef_failed + 1))
		if [ "${dupdef_rc}" -eq 1 ] && [ -n "${dupdef_names}" ]; then
			echo "RESOLVER_DUPLICATE_DEFINITION reason=duplicate_definition file=${candidate} names=${dupdef_names} parents=${dupdef_parent_labels}" >&2
			echo "::error::Conflict resolver left duplicate top-level definition(s) in ${candidate}: ${dupdef_names}. Keep one definition of each name." >&2
		else
			echo "RESOLVER_DUPLICATE_DEFINITION reason=duplicate_definition_check_error file=${candidate} names= parents=${dupdef_parent_labels}" >&2
			echo "::error::Duplicate-definition check failed for ${candidate} (internal error rc=${dupdef_rc}); rejecting the resolution." >&2
		fi
	done
	rm -rf "${dupdef_tmpdir}"
	trap - EXIT
	if [ "${dupdef_failed}" -gt 0 ]; then
		echo "::error::${dupdef_failed} touched file(s) define a top-level name twice. Aborting." >&2
		exit 1
	fi
fi

# ---------------------------------------------------------------------------
# (2c) Stacked near-copy long lines (#12884)
# ---------------------------------------------------------------------------
# PR #12778: both sides edited one ~3,000-character line of a prompt file and
# the resolution kept both wordings, one above the other.  Reject two long
# near-identical lines (adjacent, or with only blank lines between them) in a
# touched document or prompt file unless a merge parent already holds both.

_resolver_stacked_gate || exit 1

# ---------------------------------------------------------------------------
# (3) Workflow → script reference integrity
# ---------------------------------------------------------------------------
# For every modified .github/workflows/*.yml, verify the script paths it
# references all exist.  Uses the canonical checker so CI and the inline
# guard share identical logic.
workflow_files=()
while IFS= read -r touched; do
	[ -z "${touched}" ] && continue
	[ -e "${touched}" ] || continue
	case "${touched}" in
		.github/workflows/*.yml|.github/workflows/*.yaml)
			workflow_files+=("${touched}") ;;
	esac
done < "${TOUCHED_SET}"

if [ "${#workflow_files[@]}" -gt 0 ]; then
	checker="${REPO_ROOT}/scripts/check_workflow_script_refs.py"
	if [ ! -f "${checker}" ]; then
		echo "::error::check_workflow_script_refs.py not found at ${checker}" >&2
		exit 1
	fi
	if ! PYTHONDONTWRITEBYTECODE=1 python3 "${checker}" \
			--repo-root "${REPO_ROOT}" \
			--files "${workflow_files[@]}"; then
		echo "::error::Modified workflow file references nonexistent script(s). Aborting." >&2
		exit 1
	fi
fi

# ---------------------------------------------------------------------------
# (4) No conflicted path left behind
# ---------------------------------------------------------------------------
# The resolver's commit stages only the paths it touched, so a conflicted
# path it never touched stays unmerged and the commit is refused later.
# PR #6844 passed this script ("touched=1 conflicted=2 ... OK") and then
# failed at the index guard on a modify/delete changelog fragment.  Name
# such paths here, with their index stages, instead of reporting OK.
# Outside a merge (no unmerged entries) this check passes.
if git rev-parse --git-dir >/dev/null 2>&1; then
	untouched_unmerged=""
	while IFS= read -r conflicted; do
		[ -z "${conflicted}" ] && continue
		if grep -Fxq -- "${conflicted}" "${TOUCHED_SET}"; then
			continue
		fi
		stages="$(git ls-files -u -- "${conflicted}" | awk '{print $3}' | sort -u | tr '\n' ' ')"
		[ -n "${stages}" ] || continue
		untouched_unmerged="${untouched_unmerged}${conflicted} (index stages: ${stages% })"$'\n'
	done < "${CONFLICTED_SET}"
	if [ -n "${untouched_unmerged}" ]; then
		echo "::error::Conflict resolver left conflicted path(s) untouched; they would stay unmerged and block the [ai-merge-resolve] commit:" >&2
		printf '%s' "${untouched_unmerged}" | sed '/^$/d; s/^/  - /' >&2
		echo "::error::Stages 1 2 or 1 3 mean one side deleted the file: keep or delete it explicitly." >&2
		exit 1
	fi
fi

echo "check_resolver_diff: OK"
