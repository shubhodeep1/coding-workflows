#!/usr/bin/env python3
"""Keep coding-workflows' live `.claude/` copies in step with their templates.

`workflow-templates/.claude/` ships to consumer repos; this repo runs its own
copy under `.claude/`. The pipeline's editors may not edit `.claude/**`, so an
AI fix that changes a template leaves the live copy behind. That broke `main`
twice in two days (#6133 changed the template copy of the merged-PR guard,
#6176 four command templates), because parity tests compare the pairs.

Every template file must have a live copy. Copies not listed as intentionally
divergent in `.github/ai/claude_template_divergence.json` must match byte for
byte and in executable permissions.

Subcommands:
  check   Exit 1 and list missing or differing live files not allowlisted.
  plan    --before SHA --after SHA: print the relative paths (under `.claude/`)
          whose template changed in that push (or a missed earlier push) while
          the live copy did not, that differ now and are not allowlisted, or
          whose template and live copy both changed in it and still differ (the
          template wins; logged `both_changed`). `sync --dry-run` leaves those
          for the parity test.
  sync    plan, carry forward still-drifted copies from the previous sync
          branch when they match their current templates, and commit the copies
          on SYNC_BRANCH (default `ai/sync-claude-live-copies`; a new branch
          starts at the pushed commit, an existing one gets a commit whose
          parents are its old tip and the pushed commit, so the push
          fast-forwards). Lease-check the push and open a pull request into
          BASE_BRANCH unless one is already open. --dry-run stops after the copy.
          --keep-committed-security-paths with --dry-run leaves hooks and
          settings.json untouched so CI checks the committed live copies.
  review-guard --reviewed-head SHA --base SHA: print the templates (under
          `workflow-templates/.claude/`) whose uncommitted worktree edit would
          leave a twin pair different, where the pair was identical at the
          reviewed head and the PR (base...reviewed head) changed the live
          twin. The review commit step restores them (issue #10386). Exit 2 on
          any error; the caller then pushes as before.
  review-implementer-mirror --reviewed-head SHA --base SHA [--base-tip SHA]:
          print the templates (under `workflow-templates/.claude/`) the PR
          changed since its merge base while leaving the live copy untouched,
          where the pair was identical at the merge base and is identical,
          with the same live entry, at --base and --base-tip, and the worktree
          copies now differ. The review commit step mirrors them to the live
          copy (issue #12205). Exit 2 on any error; the caller then mirrors
          nothing.
  sync-finish --review-dir DIR: publish a sync that `sync` deferred for the
          AI security review (issue #10627; see below).
  premerge-hold --git-dir DIR --base SHA --head SHA --head-ref REF
          --head-repo OWNER/NAME --repository OWNER/NAME [--author-login L
          --author-type T --author-association A --title=T]: before an open PR
          merges, print one JSON line {"outcome": "held|clear|exempt|error",
          "reason", "paths", "inherited"} (issue #10612). A PR the provenance
          gate would not authorize (`is_pipeline_head_ref`,
          `is_foreign_head_repo`, `is_bot_author`, `is_untrusted_author`,
          `pr_commit_subject_refusal` on merge_base..head, the provenance
          commit cap on the drifted paths' template commits since their live
          copies last changed, a pipeline marker in the PR title) is held when it changed a template and left
          the live copy different (`pending_template_split`); drift inherited
          from the base is only counted. Exit 0 for held, clear and exempt, 2
          for error (the caller fails closed). Logs
          `CLAUDE_LIVE_SYNC premerge_hold outcome= reason= paths= inherited=`.

`sync` runs from `.github/workflows/sync-claude-live-copies.yml` on pushes to
main that touch `workflow-templates/.claude/**`. It fails open: an unreachable `before` commit (first push,
force push, shallow history) syncs nothing and logs why; the CI parity test
still reports any drift on the next pull request.

The auto-merge-eligible branch accepts only template history attributable to
merged, non-pipeline PRs targeting the sync base from this repository, authored
by non-bot OWNER/MEMBER/COLLABORATOR accounts, with clean commit subjects.
Other changes go to a separate draft PR for human review. GH_PAT is still a
broad write credential; branch provenance is a conservative signal, not proof
of a human author (a trusted collaborator can still submit AI-written content).
A ready held PR can race with draft conversion before the next push.

API budget (CLAUDE.md §15): provenance and open-PR reads use GraphQL; per run,
one aliased association lookup covers up to 30 distinct template commits,
followed by 1-3 pages per distinct merged PR and one open-PR lookup per
nonempty group. Only PR creation uses REST, at most once for each of the
authorized and held groups (two REST calls total).

Auto-approval of held paths (issue #10627): with
`CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED` unset, empty or `true`, `sync` runs the
deterministic tripwires of scripts/claude_live_sync_auto_approve.py on every
held path. A tripwire hit (or a push that also changed the gate itself) keeps
today's held draft PR, with an `Auto-approval:` line in its body. When every
path passes, `sync` publishes nothing: it writes a review bundle and
`state.json` (schema `claude_live_sync_review.v1`, hash-bound) under
CLAUDE_LIVE_SYNC_REVIEW_DIR (default `$RUNNER_TEMP/claude-live-sync-review`) and
the step output `review_pending=true`. The workflow's credential-free review
step asks one model for a verdict; `sync-finish` re-checks the bundle, parses
the verdict strictly and publishes: `approve` puts every path on the
auto-merge-eligible branch and posts one PR comment; anything else publishes
the held draft as before. All or nothing across held paths. `false` turns the
whole step off; any other value also turns it off (`skip reason=invalid_switch`).
The auto-approval adds at most one REST call (the PR comment) per approved run
and no GraphQL read.

Follow after merge (issue #12798): `live_path_class` sorts every pair into
follow (`.md` files under commands/ and docs/ not in the divergence list),
divergent (the listed command files) or guarded (hooks/, settings.json and
everything else). With CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED on (default) and
the pre-merge hold covering the repository, `follow-normalize` keeps a
commit's follow-class edits on the template and restores the live half (the
live copy follows after the merge through `sync`), `premerge-hold` reports
follow-class drift as `pending_sync` instead of holding, and `sync --dry-run
--follow-class-only` prepares push-to-main CI and the release gates. Those
lines start with `CLAUDE_LIVE_FOLLOW`.

Log lines start with `CLAUDE_LIVE_SYNC` (auto-approval lines with
`CLAUDE_LIVE_SYNC_AUTO_APPROVE`).
"""

from __future__ import annotations

import argparse
import filecmp
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import typing
from collections.abc import Callable
from datetime import datetime
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PREFIX = "workflow-templates/.claude/"
LIVE_PREFIX = ".claude/"
ALLOWLIST_PATH = ".github/ai/claude_template_divergence.json"
SECURITY_LIVE_PREFIXES = ("hooks/",)
SECURITY_LIVE_FILES = ("settings.json",)
DEFAULT_SYNC_BRANCH = "ai/sync-claude-live-copies"
HELD_BRANCH_SUFFIX = "-held"
PIPELINE_HEAD_RE = re.compile(r"^(ai|orchestrator|auto)/")
PIPELINE_MARKER_RE = re.compile(r"^\[(ai-autofix|judge-fix|ai-merge-resolve|claude-[a-z0-9-]+)\]")
SQUASHED_PR_RE = re.compile(r"\(#\d+\)\s*$")
DEFAULT_MAX_PROVENANCE_COMMITS = 30
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
SYNC_COMMIT_IDENTITY = ("-c", "user.name=github-actions[bot]", "-c", "user.email=github-actions[bot]@users.noreply.github.com")
PUSH_DETAIL_MAX = 300
URL_CREDENTIALS_RE = re.compile(r"(://)[^/@\s]+@")
AUTO_APPROVE_SWITCH = "CLAUDE_LIVE_SYNC_AUTO_APPROVE_ENABLED"
AUTO_APPROVE_LOG_PREFIX = "CLAUDE_LIVE_SYNC_AUTO_APPROVE"
AUTO_APPROVE_COMMENT_MARKER = "<!-- claude-live-sync-auto-approve:v1 -->"
REVIEW_STATE_SCHEMA = "claude_live_sync_review.v1"
REVIEW_REPLY_MAX_BYTES = 1024 * 1024


def log(message: str) -> None:
	print(f"CLAUDE_LIVE_SYNC {message}", file=sys.stderr)


def load_divergent(root: Path) -> set[str]:
	data = json.loads((root / ALLOWLIST_PATH).read_text(encoding="utf-8"))
	divergent = data.get("divergent") if isinstance(data, dict) else None
	if not isinstance(divergent, dict):
		raise ValueError(f"{ALLOWLIST_PATH}: 'divergent' must be an object of path -> reason")
	if any(not isinstance(reason, str) or not reason.strip() for reason in divergent.values()):
		raise ValueError(f"{ALLOWLIST_PATH}: each divergent path needs a non-empty reason")
	return set(divergent)


def paired_paths(root: Path) -> list[str]:
	"""Template paths (under `.claude/`) expected to have a live file."""
	template_root = root / TEMPLATE_PREFIX
	if template_root.is_symlink() or template_root.parent.is_symlink():
		raise ValueError(f"unsafe template symlink: {template_root}")
	pairs: list[str] = []
	for template in sorted(template_root.rglob("*")):
		if template.is_symlink():
			raise ValueError(f"unsafe template symlink: {template}")
		if not template.is_file():
			continue
		relative = template.relative_to(template_root).as_posix()
		pairs.append(relative)
	return pairs


def mismatched(root: Path) -> list[str]:
	divergent = load_divergent(root)
	if (root / LIVE_PREFIX).is_symlink():
		raise ValueError(f"unsafe live symlink: {LIVE_PREFIX}")
	drift: list[str] = []
	for relative in paired_paths(root):
		if any((root / LIVE_PREFIX / part).is_symlink() for part in (Path(relative), *Path(relative).parents)):
			raise ValueError(f"unsafe live symlink: {relative}")
		if relative in divergent:
			continue
		if (
			not (root / LIVE_PREFIX / relative).is_file()
			or not filecmp.cmp(root / TEMPLATE_PREFIX / relative, root / LIVE_PREFIX / relative, shallow=False)
			or ((root / TEMPLATE_PREFIX / relative).stat().st_mode & 0o111)
			!= ((root / LIVE_PREFIX / relative).stat().st_mode & 0o111)
		):
			drift.append(relative)
	return drift


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)


def changed_files(root: Path, before: str, after: str) -> set[str] | None:
	if not before or set(before) == {"0"}:
		log(f"skip reason=no_before_commit before={before or 'empty'}")
		return None
	if _git(root, "cat-file", "-e", f"{before}^{{commit}}", check=False).returncode != 0:
		log(f"skip reason=before_commit_unreachable before={before}")
		return None
	result = _git(root, "diff", "--name-only", before, after, check=False)
	if result.returncode != 0:
		log(f"skip reason=diff_failed before={before} after={after}")
		return None
	return {line for line in result.stdout.splitlines() if line}


def plan(root: Path, before: str, after: str, *, recover_both_changed: bool = True) -> list[str]:
	changed = changed_files(root, before, after)
	if changed is None:
		return []
	drifted = set(mismatched(root))
	paths: list[str] = []
	for relative in paired_paths(root):
		if relative not in drifted:
			continue
		if LIVE_PREFIX + relative in changed:
			# Issue #8405: a push that changed both copies and left them
			# different would otherwise keep main's strict parity red forever.
			# The template is the source of truth; provenance routing still
			# decides the PR. It holds the path as no_template_commits unless a
			# later commit in the push changed only the template, which goes
			# through the normal provenance check. A live-only change is a
			# deliberate edit and stays untouched.
			if TEMPLATE_PREFIX + relative in changed:
				if recover_both_changed:
					log(f"both_changed path={LIVE_PREFIX}{relative} action=template_wins")
					paths.append(relative)
				else:
					log(f"both_changed path={LIVE_PREFIX}{relative} action=left_for_parity")
			continue
		if TEMPLATE_PREFIX + relative in changed:
			paths.append(relative)
			continue
		# A queued push may be superseded or an earlier sync may fail. Only
		# recover drift when the template was changed after the live copy.
		template_revision = _git(root, "log", "-1", "--format=%H", after, "--", TEMPLATE_PREFIX + relative, check=False)
		live_revision = _git(root, "log", "-1", "--format=%H", after, "--", LIVE_PREFIX + relative, check=False)
		if template_revision.returncode != 0 or live_revision.returncode != 0:
			continue
		template_sha = template_revision.stdout.strip()
		live_sha = live_revision.stdout.strip()
		if template_sha and (not live_sha or (
			live_sha != template_sha
			and _git(root, "merge-base", "--is-ancestor", live_sha, template_sha, check=False).returncode == 0
		)):
			paths.append(relative)
		elif template_sha and live_sha == template_sha:
			# One commit last touched both copies and they still differ (the
			# #8316 state); its own sync run was skipped or failed. A later
			# live-only edit gives the live copy a newer commit and is kept.
			if recover_both_changed:
				log(f"both_changed path={LIVE_PREFIX}{relative} action=template_wins")
				paths.append(relative)
			else:
				log(f"both_changed path={LIVE_PREFIX}{relative} action=left_for_parity")
	return paths


def is_pipeline_head_ref(ref: object) -> bool:
	"""True when <ref> is a pipeline head branch the provenance gate never authorizes."""
	return isinstance(ref, str) and bool(PIPELINE_HEAD_RE.match(ref))


def is_foreign_head_repo(head_repo: object, repository: str) -> bool:
	"""True when the PR head repository name is not <repository> (casefold); a missing name is foreign."""
	return not isinstance(head_repo, str) or head_repo.casefold() != repository.casefold()


def is_bot_author(user_type: object, login: object) -> bool:
	"""True when the PR author is not a plain `User` or its login ends in `[bot]` (the gate's bot_author)."""
	return user_type != "User" or not isinstance(login, str) or login.lower().endswith("[bot]")


def is_untrusted_author(association: object) -> bool:
	"""True when the PR author association is not OWNER/MEMBER/COLLABORATOR (the gate's untrusted_author)."""
	return not isinstance(association, str) or association not in TRUSTED_AUTHOR_ASSOCIATIONS


def pr_commit_subject_refusal(subject: str) -> str:
	"""The gate's refusal for one PR commit subject: pr_commit_marker, squashed_pr_commit or ""."""
	if PIPELINE_MARKER_RE.match(subject):
		return "pr_commit_marker"
	if SQUASHED_PR_RE.search(subject):
		return "squashed_pr_commit"
	return ""


def _gh_json(*args: str) -> object:
	result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=True)
	return json.loads(result.stdout or "null")


def _commit_pull_requests_graphql(repository: str, shas: list[str]) -> dict[str, object]:
	"""Map commit SHA to REST-shaped associated PRs with one aliased GraphQL call.

	Input is at most 30 validated commit SHAs; output has one list per SHA. The
	helper issues exactly one API call and raises on partial or malformed data so
	the caller can hold every affected path rather than authorizing from a cache
	miss.
	"""
	if not shas:
		return {}
	owner, name = repository.split("/", 1)
	query_variables = ",".join(["$owner:String!", "$name:String!", *(f"$sha{index}:GitObjectID!" for index in range(len(shas)))])
	query_fields = "".join(
		"commit%d:object(oid:$sha%d){... on Commit{associatedPullRequests(first:100){nodes{number mergedAt headRefName baseRefName headRepository{nameWithOwner} author{login __typename} authorAssociation} pageInfo{hasNextPage}}}}"
		% (index, index)
		for index in range(len(shas))
	)
	query = f"query({query_variables}){{repository(owner:$owner,name:$name){{{query_fields}}}}}"
	arguments = ["graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}"]
	for index, sha in enumerate(shas):
		arguments.extend(("-f", f"sha{index}={sha}"))
	result = _gh_json(*arguments)
	try:
		if not isinstance(result, dict) or result.get("errors"):
			raise ValueError("invalid commit associations")
		repository_data = result["data"]["repository"]
		response_cache: dict[str, object] = {}
		for index, sha in enumerate(shas):
			connection = repository_data[f"commit{index}"]["associatedPullRequests"]
			if connection["pageInfo"]["hasNextPage"] is not False or not isinstance(connection["nodes"], list):
				raise ValueError("invalid commit associations")
			response_cache[sha] = [
				{
					"number": pull_request["number"], "merged_at": pull_request["mergedAt"],
					"head": {"ref": pull_request["headRefName"], "repo": {"full_name": pull_request["headRepository"]["nameWithOwner"]} if pull_request["headRepository"] else None},
					"base": {"ref": pull_request["baseRefName"]},
					"user": {"login": pull_request["author"]["login"], "type": pull_request["author"]["__typename"]} if pull_request["author"] else None,
					"author_association": pull_request["authorAssociation"],
				}
				for pull_request in connection["nodes"]
			]
		return response_cache
	except (KeyError, TypeError, ValueError):
		raise ValueError("invalid commit associations") from None


def _pull_request_commits_graphql(repository: str, number: int, cursor: str | None) -> tuple[list[object], str | None, bool, int]:
	"""Return one 100-commit GraphQL page plus cursor metadata; malformed data fails closed."""
	owner, name = repository.split("/", 1)
	query = """query($owner:String!,$name:String!,$number:Int!,$cursor:String){repository(owner:$owner,name:$name){pullRequest(number:$number){commits(first:100,after:$cursor){nodes{commit{message}} totalCount pageInfo{hasNextPage endCursor}}}}}"""
	arguments = ["graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}"]
	if cursor is not None:
		arguments.extend(("-f", f"cursor={cursor}"))
	result = _gh_json(*arguments)
	try:
		if not isinstance(result, dict) or result.get("errors"):
			raise ValueError("invalid PR commits")
		connection = result["data"]["repository"]["pullRequest"]["commits"]
		entries = connection["nodes"]
		next_cursor = connection["pageInfo"]["endCursor"]
		has_next_page = connection["pageInfo"]["hasNextPage"]
		total_count = connection["totalCount"]
		if (
			not isinstance(entries, list)
			or not isinstance(has_next_page, bool)
			or not isinstance(total_count, int)
			or isinstance(total_count, bool)
			or (has_next_page and not isinstance(next_cursor, str))
		):
			raise ValueError("invalid PR commits")
		return entries, next_cursor, has_next_page, total_count
	except (KeyError, TypeError, ValueError):
		raise ValueError("invalid PR commits") from None


def _open_sync_prs_graphql(repository: str, branch: str, base: str) -> object:
	"""Return REST-shaped open sync PRs using one GraphQL read; malformed data fails closed."""
	owner, name = repository.split("/", 1)
	query = """query($owner:String!,$name:String!,$branch:String!,$base:String!){repository(owner:$owner,name:$name){pullRequests(first:100,states:OPEN,headRefName:$branch,baseRefName:$base){nodes{number state isDraft id headRefName baseRefName headRepository{nameWithOwner}} pageInfo{hasNextPage}}}}"""
	result = _gh_json(
		"graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}",
		"-f", f"branch={branch}", "-f", f"base={base}",
	)
	try:
		if not isinstance(result, dict) or result.get("errors"):
			raise ValueError("invalid open PRs")
		connection = result["data"]["repository"]["pullRequests"]
		if connection["pageInfo"]["hasNextPage"] is not False or not isinstance(connection["nodes"], list):
			raise ValueError("invalid open PRs")
		return [
			{
				"number": pull_request["number"], "state": pull_request["state"].lower(),
				"draft": pull_request["isDraft"], "node_id": pull_request["id"],
				"head": {"ref": pull_request["headRefName"], "repo": {"full_name": pull_request["headRepository"]["nameWithOwner"]} if pull_request["headRepository"] else None},
				"base": {"ref": pull_request["baseRefName"]},
			}
			for pull_request in connection["nodes"]
		]
	except (AttributeError, KeyError, TypeError, ValueError):
		raise ValueError("invalid open PRs") from None


def _is_sync_pr(pr: object, repository: str, branch: str, base: str) -> bool:
	if not isinstance(pr, dict):
		return False
	head = pr.get("head")
	pr_base = pr.get("base")
	if not isinstance(head, dict) or not isinstance(pr_base, dict) or not isinstance(head.get("repo"), dict):
		return False
	head_repo = head["repo"].get("full_name")
	return (
		isinstance(head_repo, str)
		and head_repo.casefold() == repository.casefold()
		and head.get("ref") == branch
		and pr_base.get("ref") == base
		and pr.get("state", "open") == "open"
	)


def _template_commits(root: Path, relative: str, after: str) -> list[tuple[str, str]] | None:
	try:
		live_revision = _git(root, "log", "-1", "--format=%H", after, "--", LIVE_PREFIX + relative, check=False)
	except OSError:
		return None
	if live_revision.returncode != 0:
		return None
	live_sha = live_revision.stdout.strip()
	if live_sha and not re.fullmatch(r"[0-9a-f]{40,64}", live_sha):
		return None
	range_ref = f"{live_sha}..{after}" if live_sha else after
	try:
		history = _git(root, "log", "--format=%H%x09%s", range_ref, "--", TEMPLATE_PREFIX + relative, check=False)
	except OSError:
		return None
	if history.returncode != 0:
		return None
	commits: list[tuple[str, str]] = []
	for line in history.stdout.splitlines():
		sha, separator, subject = line.partition("\t")
		if not separator or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
			return None
		commits.append((sha, subject))
	return commits


def _commit_authorization(
	repository: str, sha: str, subject: str,
	pr_cache: dict[str, object], commit_cache: dict[int, object],
	base_branch: str | None = None,
) -> tuple[bool, str, str]:
	if PIPELINE_MARKER_RE.match(subject):
		return False, "pipeline_commit_marker", "none"
	base_branch = base_branch or os.environ.get("BASE_BRANCH") or "main"
	try:
		# The sync-branch PR lookup cannot establish the source commit's provenance.
		if sha not in pr_cache:
			raise ValueError("commit associations unavailable")
		associations = pr_cache[sha]
		if not isinstance(associations, list) or len(associations) >= 100 or any(not isinstance(pr, dict) for pr in associations):
			raise ValueError("invalid commit associations")
		for pr in associations:
			merged_at = pr.get("merged_at")
			if merged_at is not None:
				if not isinstance(merged_at, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", merged_at):
					raise ValueError("invalid merge timestamp")
				datetime.strptime(merged_at, "%Y-%m-%dT%H:%M:%SZ")
		merged = [pr for pr in associations if pr.get("merged_at")]
		if not merged:
			return False, "no_merged_pr", "none"
		for pr in merged:
			number = pr.get("number")
			head = pr.get("head")
			if not isinstance(number, int) or isinstance(number, bool) or number <= 0 or not isinstance(head, dict) or not isinstance(head.get("ref"), str):
				raise ValueError("invalid merged PR")
			if is_pipeline_head_ref(head["ref"]):
				return False, "pipeline_branch", str(number)
			base = pr.get("base")
			if not isinstance(base, dict) or not isinstance(base.get("ref"), str):
				raise ValueError("invalid PR base")  # noqa: TRY004 - malformed API data holds the path
			if base["ref"] != base_branch:
				return False, "base_mismatch", str(number)
			head_repo = head.get("repo")
			if not isinstance(head_repo, dict):
				return False, "foreign_head_repo", str(number)
			if not isinstance(head_repo.get("full_name"), str):
				raise ValueError("invalid head repository")  # noqa: TRY004 - malformed API data holds the path
			if is_foreign_head_repo(head_repo["full_name"], repository):
				return False, "foreign_head_repo", str(number)
			user = pr.get("user")
			if not isinstance(user, dict) or not isinstance(user.get("login"), str):
				raise ValueError("invalid PR author")  # noqa: TRY004 - malformed API data holds the path
			if is_bot_author(user.get("type"), user["login"]):
				return False, "bot_author", str(number)
			association = pr.get("author_association")
			if is_untrusted_author(association):
				return False, "untrusted_author", str(number)
		for pr in merged:
			number = pr["number"]
			if number not in commit_cache:
				entries: list[object] = []
				cursor = None
				for _page in range(3):
					batch, cursor, has_next_page, total_count = _pull_request_commits_graphql(repository, number, cursor)
					if total_count >= 250 or any(not isinstance(item, dict) for item in batch):
						return False, "pr_commits_truncated", str(number)
					entries.extend(batch)
					if not has_next_page:
						break
				else:
					return False, "pr_commits_truncated", str(number)
				if len(entries) != total_count:
					raise ValueError("incomplete PR commits")
				commit_cache[number] = entries
			entries = commit_cache[number]
			if not isinstance(entries, list) or not entries:
				raise ValueError("empty PR commits")
			for entry in entries:
				commit = entry.get("commit") if isinstance(entry, dict) else None
				message = commit.get("message") if isinstance(commit, dict) else None
				if not isinstance(message, str) or not message:
					raise ValueError("invalid PR commit subject")
				pr_subject = message.splitlines()[0]
				subject_refusal = pr_commit_subject_refusal(pr_subject)
				if subject_refusal:
					return False, subject_refusal, str(number)
	except (subprocess.CalledProcessError, OSError, ValueError):
		return False, "api_failed", "none"
	return True, "", str(merged[0]["number"])


def _classify_paths(root: Path, paths: list[str], after: str, repository: str, base_branch: str | None = None) -> tuple[list[str], dict[str, tuple[str, str, str]]]:
	authorized: list[str] = []
	held: dict[str, tuple[str, str, str]] = {}
	commit_cache: dict[int, object] = {}
	try:
		cap = int(os.environ.get("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", str(DEFAULT_MAX_PROVENANCE_COMMITS)))
	except ValueError:
		cap = DEFAULT_MAX_PROVENANCE_COMMITS
	if cap <= 0:
		cap = DEFAULT_MAX_PROVENANCE_COMMITS
	seen: set[str] = set()
	path_commits: dict[str, list[tuple[str, str]] | None] = {}
	for relative in paths:
		commits = _template_commits(root, relative, after)
		path_commits[relative] = commits
		if commits and len(seen | {sha for sha, _subject in commits}) <= cap:
			seen.update(sha for sha, _subject in commits)
	try:
		pr_cache = _commit_pull_requests_graphql(repository, sorted(seen))
	except (subprocess.CalledProcessError, OSError, ValueError):
		pr_cache = {}
	seen.clear()
	for relative in paths:
		commits = path_commits[relative]
		reason, sha12, pr_number = "", "none", "none"
		if commits is None:
			reason = "history_failed"
		elif not commits:
			reason = "no_template_commits"
		elif len(seen | {sha for sha, _ in commits}) > cap:
			reason = "provenance_cap_exceeded"
			sha12 = commits[0][0][:12]
		else:
			seen.update(sha for sha, _ in commits)
			for sha, subject in commits:
				ok, reason, pr_number = _commit_authorization(repository, sha, subject, pr_cache, commit_cache, base_branch=base_branch)
				if not ok:
					sha12 = sha[:12]
					break
		if reason:
			held[relative] = (reason, sha12, pr_number)
			log(f"held path={LIVE_PREFIX}{relative} reason={reason} commit={sha12} pr={pr_number}")
		else:
			authorized.append(relative)
			log(f"authorized path={LIVE_PREFIX}{relative} commits={len(commits)}")
	return authorized, held


def _carry_forward(root: Path, after: str, branch: str, paths: list[str], drifted: set[str]) -> tuple[str, list[str]] | None:
	previous_sha = ""
	extra_paths: list[str] = []
	remote_result = _git(root, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}", check=False)
	if remote_result.returncode == 0:
		previous_sha = remote_result.stdout.partition("\t")[0]
		if (
			not re.fullmatch(r"[0-9a-f]{40,64}", previous_sha)
			or _git(root, "fetch", "--no-tags", "origin", f"refs/heads/{branch}", check=False).returncode != 0
			or _git(root, "rev-parse", "FETCH_HEAD", check=False).stdout.strip() != previous_sha
		):
			log("error reason=sync_branch_fetch_failed")
			return None
		prior_paths = _git(root, "diff", "--name-only", f"{after}...FETCH_HEAD", "--", LIVE_PREFIX, check=False)
		main_paths = _git(root, "diff", "--name-only", f"FETCH_HEAD...{after}", "--", LIVE_PREFIX, check=False)
		if prior_paths.returncode != 0 or main_paths.returncode != 0:
			log("error reason=sync_branch_diff_failed")
			return None
		main_changed = set(main_paths.stdout.splitlines())
		for path in prior_paths.stdout.splitlines():
			if not path.startswith(LIVE_PREFIX):
				continue
			prior_relative = path[len(LIVE_PREFIX):]
			if prior_relative not in drifted or path in main_changed or prior_relative in paths:
				continue
			prior_copy = _git(root, "show", f"FETCH_HEAD:{path}", check=False)
			try:
				carried_template_text = (root / TEMPLATE_PREFIX / prior_relative).read_text(encoding="utf-8")
			except OSError:
				log(f"error reason=template_read_failed path={TEMPLATE_PREFIX}{prior_relative}")
				return None
			if prior_copy.returncode == 0 and prior_copy.stdout == carried_template_text:
				extra_paths.append(prior_relative)
	elif remote_result.returncode != 2:
		log("error reason=sync_branch_lookup_failed")
		return None
	return previous_sha, extra_paths


def _copy_template_to_live(root: Path, relative: str) -> None:
	"""Copy one template over its live copy: content and permission bits, fresh mtime.

	Not `shutil.copy2` (issue #11480): it carries the template's mtime onto the
	live file, which is rewritten in place (same inode). On a same-size edit
	git's stat cache then sees an unchanged file, `git add` stages nothing and
	the commit fails with `git_stage_failed`.
	"""
	src = root / TEMPLATE_PREFIX / relative
	dst = root / LIVE_PREFIX / relative
	dst.parent.mkdir(parents=True, exist_ok=True)
	shutil.copyfile(src, dst)
	shutil.copymode(src, dst)


def _commit_and_push(root: Path, branch: str, after: str, relatives: list[str], previous_sha: str, message: str) -> bool:
	try:
		_git(root, "checkout", "-B", branch, after)
		for relative in relatives:
			_copy_template_to_live(root, relative)
			log(f"copied path={LIVE_PREFIX}{relative}")
		_git(root, "add", "--", *[LIVE_PREFIX + relative for relative in relatives])
		_git(root, *SYNC_COMMIT_IDENTITY, "commit", "-q", "-m", message)
		if previous_sha:
			# Branch rulesets refuse non-fast-forward pushes and branch deletion
			# on every branch, so a sync branch rebuilt from `after` could never
			# replace an existing one (run 38364113936). Keep the tree just
			# committed but give it two parents, the remote tip and `after`: the
			# push fast-forwards, and the pull request diff against main (merge
			# base `after`) still shows only the copied live files.
			tree = _git(root, "rev-parse", "HEAD^{tree}").stdout.strip()
			merged = _git(root, *SYNC_COMMIT_IDENTITY, "commit-tree", tree, "-p", previous_sha, "-p", after, "-m", message).stdout.strip()
			_git(root, "reset", "-q", "--soft", merged)
			log(f"fast_forward branch={branch} previous={previous_sha[:12]} after={after[:12]}")
	except subprocess.CalledProcessError as exc:
		# Issue #11480: `git commit` prints "nothing to commit" on stdout with
		# an empty stderr; fall back to stdout so the line names the reason.
		stage_detail = _push_failure_detail(exc.stderr)
		if stage_detail == "none":
			stage_detail = _push_failure_detail(exc.stdout)
		log(f"error reason=git_stage_failed detail={stage_detail}")
		return False
	except OSError:
		log("error reason=git_stage_failed")
		return False
	try:
		_git(root, "push", f"--force-with-lease=refs/heads/{branch}:{previous_sha}", "origin", f"HEAD:refs/heads/{branch}")
	except subprocess.CalledProcessError as exc:
		log(f"error reason=push_failed branch={branch} detail={_push_failure_detail(exc.stderr)}")
		return False
	return True


def _push_failure_detail(stderr: object) -> str:
	"""One log-safe line from git's push error: no URL credentials, no spaces, bounded."""
	text = stderr if isinstance(stderr, str) else ""
	lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("To ")]
	detail = URL_CREDENTIALS_RE.sub(r"\1", " | ".join(lines))
	detail = "".join(char if 32 < ord(char) < 127 else "_" for char in detail)
	return detail[:PUSH_DETAIL_MAX] or "none"


def _open_or_refresh_pr(repository: str, owner: str, branch: str, base: str, title: str, body: str, *, draft: bool, relatives: list[str], push: Callable[[], bool]) -> int | None:
	if not draft and not push():
		return None
	try:
		open_prs = _open_sync_prs_graphql(repository, branch, base)
	except (subprocess.CalledProcessError, OSError, ValueError):
		log("error reason=api_failed stage=lookup")
		return None
	if not isinstance(open_prs, list):
		log("error reason=api_failed stage=lookup_invalid_response")
		return None
	matches = [pr for pr in open_prs if _is_sync_pr(pr, repository, branch, base)]
	for pr in open_prs:
		if _is_sync_pr(pr, repository, branch, base):
			continue
		pr_number = pr.get("number") if isinstance(pr, dict) else None
		pr_number = pr_number if isinstance(pr_number, int) and not isinstance(pr_number, bool) else "unknown"
		if not isinstance(pr, dict) or not isinstance(pr.get("head"), dict) or not isinstance(pr.get("base"), dict):
			reason = "invalid_entry"
		elif (
			not isinstance(pr["head"].get("repo"), dict)
			or not isinstance(pr["head"]["repo"].get("full_name"), str)
			or pr["head"]["repo"]["full_name"].casefold() != repository.casefold()
		):
			reason = "head_repo_mismatch"
		elif pr["head"].get("ref") != branch:
			reason = "head_ref_mismatch"
		elif pr["base"].get("ref") != base:
			reason = "base_mismatch"
		else:
			reason = "invalid_entry"
		log(f"ignored_pr pr={pr_number} reason={reason}")
	open_prs = matches
	if draft and open_prs:
		pr = open_prs[0]
		if not isinstance(pr.get("draft"), bool) or not isinstance(pr.get("node_id"), str):
			log("error reason=api_failed stage=lookup_invalid_response")
			return None
		if not pr["draft"]:
			try:
				converted = _gh_json("graphql", "-f", "query=mutation($id:ID!){convertPullRequestToDraft(input:{pullRequestId:$id}){pullRequest{isDraft}}}", "-f", f"id={pr['node_id']}")
				if not isinstance(converted, dict) or converted.get("errors") or converted.get("data", {}).get("convertPullRequestToDraft", {}).get("pullRequest", {}).get("isDraft") is not True:
					raise ValueError("draft conversion unconfirmed")
			except (subprocess.CalledProcessError, OSError, ValueError, AttributeError):
				log("error reason=api_failed stage=convert_to_draft")
				return None
			log(f"converted_to_draft pr={pr.get('number')}")
	if draft and not push():
		return None
	if open_prs:
		number = open_prs[0].get("number")
		if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
			log("error reason=api_failed stage=lookup_invalid_response")
			return None
		if draft:
			log(f"held branch={branch} pr={number} paths={len(relatives)}")
		else:
			log(f"updated pr={number} branch={branch} base={base} paths={len(relatives)}")
		return number
	try:
		created = _gh_json(
			"-X", "POST", f"repos/{repository}/pulls",
			"-f", f"title={title}", "-f", f"head={branch}", "-f", f"base={base}", "-f", f"body={body}",
			*(["-F", "draft=true"] if draft else []),
		)
	except (subprocess.CalledProcessError, OSError, ValueError):
		log("error reason=api_failed stage=create")
		return None
	number = created.get("number") if isinstance(created, dict) else None
	if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
		log("error reason=api_failed stage=create_invalid_response")
		return None
	if draft:
		log(f"opened pr={number} draft=true branch={branch} paths={len(relatives)}")
		log(f"held branch={branch} pr={number} paths={len(relatives)}")
	else:
		log(f"opened pr={number} branch={branch} paths={len(relatives)}")
	return number


def _write_outputs(
	held_pr: int | None, held: dict[str, tuple[str, str, str]], *, held_detail: str = "", auto_approved: bool = False,
) -> None:
	output = os.environ.get("GITHUB_OUTPUT")
	if not output:
		return
	summary = "; ".join(f"{LIVE_PREFIX}{relative} ({reason}, commit {sha}, PR {pr})" for relative, (reason, sha, pr) in held.items())
	summary = "".join(char for char in summary if 32 <= ord(char) <= 126)[:1500]
	detail = " | ".join(held_detail.split(" | ")[:5]) if held_detail else ""
	detail = "".join(char for char in detail if 32 <= ord(char) <= 126)[:700]
	with open(output, "a", encoding="utf-8") as stream:
		stream.write(
			f"held={'true' if held else 'false'}\nheld_pr={held_pr or ''}\nheld_summary={summary}\n"
			f"held_detail={detail}\nauto_approved={'true' if auto_approved else 'false'}\n"
		)


def is_security_live_path(relative: str) -> bool:
	return relative.startswith(SECURITY_LIVE_PREFIXES) or relative in SECURITY_LIVE_FILES


# Issue #12798: template-first `.claude` commands and docs. A follow-class live
# copy is never written by a feature PR; it follows after the merge through
# sync-claude-live-copies.yml (tripwires plus the isolated AI review).
FOLLOW_SWITCH = "CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED"
FOLLOW_LOG_PREFIX = "CLAUDE_LIVE_FOLLOW"
FOLLOW_HOLD_SWITCH = "CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED"
FOLLOW_HOLD_REPOSITORY_ENV = "CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY"
FOLLOW_DEFAULT_HOLD_REPOSITORY = "shubhodeep1/coding-workflows"
FOLLOW_LIVE_ROOTS = ("commands/", "docs/")


def _follow_flag_off(value: object) -> bool:
	return isinstance(value, str) and value.strip().lower() in {"false", "0", "no", "off"}


def follow_after_merge_active(repository: object) -> bool:
	"""True when the follow-after-merge rule applies to <repository> (issue #12798).

	All three must hold: CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED is not off
	(unset means on), CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED is not off (unset
	means on), and CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY (default
	shubhodeep1/coding-workflows, `*` for any) names <repository>, compared
	case-insensitively. Consumer repositories therefore see no change.
	"""
	if _follow_flag_off(os.environ.get(FOLLOW_SWITCH, "")) or _follow_flag_off(os.environ.get(FOLLOW_HOLD_SWITCH, "")):
		return False
	if not isinstance(repository, str) or not repository.strip():
		return False
	hold_repository = (os.environ.get(FOLLOW_HOLD_REPOSITORY_ENV) or FOLLOW_DEFAULT_HOLD_REPOSITORY).strip()
	return hold_repository == "*" or hold_repository.lower() == repository.strip().lower()


def live_path_class(relative: str, divergent: set[str] | frozenset[str]) -> str:
	"""The one classification every caller uses (issue #12798): follow, divergent or guarded.

	guarded: hooks/, settings.json and anything that is not a `.md` file under
	commands/ or docs/ (checked first, so listing a hook or settings.json as
	divergent never changes its class). divergent: a commands/ or docs/ `.md`
	file listed in the divergence allowlist. follow: every other commands/ or
	docs/ `.md` file, existing or new.
	"""
	if (
		is_security_live_path(relative)
		or not relative.startswith(FOLLOW_LIVE_ROOTS)
		or not relative.endswith(".md")
	):
		return "guarded"
	return "divergent" if relative in divergent else "follow"


def _follow_log(message: str) -> None:
	print(f"{FOLLOW_LOG_PREFIX} {message}", file=sys.stderr)


def _unsafe_sync_branch(root: Path, branch: str, base: str) -> bool:
	return (
		branch == base
		or branch.endswith(HELD_BRANCH_SUFFIX)
		or (branch != DEFAULT_SYNC_BRANCH and not branch.startswith(DEFAULT_SYNC_BRANCH + "-"))
		or _git(root, "check-ref-format", "--branch", branch, check=False).returncode != 0
	)


def sync_follow_class_only(root: Path) -> int:
	"""History-free CI preparation (issue #12798): copy drifted follow-class templates over their live copies.

	Used by push-to-main CI and the release gates, whose depth-1 checkouts
	cannot run `plan()`. Hooks, settings.json and other guarded or divergent
	drift are never copied, so it still fails the parity test. With the
	follow switch off (or outside the hold's repository) nothing is copied.
	"""
	if not follow_after_merge_active(os.environ.get("GITHUB_REPOSITORY", "")):
		# Same reason split as follow_normalize: only the follow switch itself is `switch_off`.
		inactive_reason = "switch_off" if _follow_flag_off(os.environ.get(FOLLOW_SWITCH, "")) else "not_sync_repository"
		log(f"dry_run_follow_only copied=0 kept_other=0 reason={inactive_reason}")
		return 0
	divergent = load_divergent(root)
	drift = mismatched(root)
	follow = [relative for relative in drift if live_path_class(relative, divergent) == "follow"]
	for relative in follow:
		_copy_template_to_live(root, relative)
		log(f"copied path={LIVE_PREFIX}{relative}")
	log(f"dry_run_follow_only copied={len(follow)} kept_other={len(drift) - len(follow)}")
	return 0


def sync(root: Path, before: str, after: str, *, dry_run: bool, keep_committed_security_paths: bool = False, follow_class_only: bool = False) -> int:
	if follow_class_only:
		if not dry_run:
			log("error reason=follow_class_only_requires_dry_run")
			return 1
		return sync_follow_class_only(root)
	# Dry runs (CI parity prep) must not mask both-copies drift (issue #8405).
	paths = plan(root, before, after, recover_both_changed=not dry_run)
	if not paths:
		log(f"nothing_to_sync before={before} after={after}")
		return 0
	if dry_run and keep_committed_security_paths:
		kept_committed_security_paths = [relative for relative in paths if is_security_live_path(relative)]
		for relative in kept_committed_security_paths:
			log(f"dry_run_kept_committed path={LIVE_PREFIX}{relative} reason=security_path")
		paths = [relative for relative in paths if not is_security_live_path(relative)]
		if not paths:
			log(f"nothing_to_sync before={before} after={after} kept_committed={len(kept_committed_security_paths)}")
			return 0
	repository = os.environ.get("GITHUB_REPOSITORY", "")
	branch = os.environ.get("SYNC_BRANCH") or DEFAULT_SYNC_BRANCH
	base = os.environ.get("BASE_BRANCH") or "main"
	if not dry_run and _unsafe_sync_branch(root, branch, base):
		log("error reason=unsafe_sync_branch")
		return 1
	if dry_run:
		# CI preparation never writes to the remote; the provenance gate applies
		# only to the privileged sync, not to disposable test checkouts.
		for relative in paths:
			_copy_template_to_live(root, relative)
			log(f"copied path={LIVE_PREFIX}{relative}")
		return 0
	if not repository or "/" not in repository:
		log("error reason=missing_repository")
		return 1
	previous_shas: dict[str, str] = {}
	for target_branch in (branch, branch + HELD_BRANCH_SUFFIX):
		carried = _carry_forward(root, after, target_branch, paths, set(mismatched(root)))
		if carried is None:
			return 1
		previous_shas[target_branch], additional = carried
		paths.extend(path for path in additional if path not in paths)
	authorized, held = _classify_paths(root, paths, after, repository, base_branch=base)
	held_note = ""
	held_detail = ""
	if held:
		# Issue #10627: tripwires first; when every held path passes, defer to
		# the credential-free review step and publish nothing here.
		deferred, held_note, held_detail = _auto_approve_gate(
			root, before, after, branch=branch, base=base, authorized=authorized, held=held, previous_shas=previous_shas,
		)
		if deferred:
			return 0
	held_pr = _publish(
		root, repository=repository, branch=branch, base=base, after=after,
		authorized=authorized, held=held, previous_shas=previous_shas, held_note=held_note,
	)
	if held_pr is None:
		return 1
	_write_outputs(held_pr or None, held, held_detail=held_detail)
	return 0


def _publish(
	root: Path, *, repository: str, branch: str, base: str, after: str,
	authorized: list[str], held: dict[str, tuple[str, str, str]], previous_shas: dict[str, str],
	approval: dict[str, object] | None = None, held_note: str = "",
) -> int | None:
	"""Push and open/refresh the authorized PR, then the held draft PR.

	Returns the held PR number (0 when nothing is held) or None on error.
	With `approval` unset and `held_note` empty this is the pre-#10627 flow.
	"""
	short_after = after[:12]
	owner = repository.split("/", 1)[0]
	if authorized:
		approved_paths = approval.get("paths", {}) if approval else {}
		approval_lines = "".join(
			f"- .claude/{relative} (+{added}/-{removed})\n" for relative, (added, removed) in approved_paths.items()
		) if approval else ""
		message = (
			f"chore(.claude): sync live copies with their templates after {short_after}\n\n"
			"The pipeline's editors cannot edit .claude/**. Copy the templates for:\n\n"
			+ "".join(f"- .claude/{relative}\n" for relative in authorized)
			+ "\nCopied by scripts/sync_claude_live_copies.py (sync-claude-live-copies.yml).\n"
			+ (f"\nAuto-approved (tripwires pass; AI security review approve):\n{approval_lines}" if approval else "")
		)
		body = (
			"Syncs live `.claude/` copies with their `workflow-templates/.claude/` templates "
			f"after `{short_after}`:\n\n"
			+ "".join(f"- `.claude/{relative}`\n" for relative in authorized)
			+ "\nThe pipeline's editors cannot edit `.claude/**`, so a template-only change leaves this repo's own copy "
			"behind and fails the parity tests on every PR. Opened by `scripts/sync_claude_live_copies.py` from the "
			"`sync-claude-live-copies.yml` workflow.\n"
			+ (f"\nAuto-approved (tripwires pass; AI security review approve):\n\n{approval_lines}" if approval else "")
		)
		number = _open_or_refresh_pr(
			repository, owner, branch, base, f"chore(.claude): sync live copies with their templates ({short_after})", body,
			draft=False, relatives=authorized,
			push=lambda: _commit_and_push(root, branch, after, authorized, previous_shas[branch], message),
		)
		if number is None:
			return None
		if approval:
			_post_auto_approve_comment(repository, number, short_after, approval)
	held_pr = 0
	if held:
		held_branch = branch + HELD_BRANCH_SUFFIX
		held_paths = list(held)
		held_lines = "".join(f"- `.claude/{relative}`: {reason} (commit {sha}, PR {pr})\n" for relative, (reason, sha, pr) in held.items())
		safe_note = _ascii(held_note, 300)
		held_body = (
			f"Template changes after `{short_after}` require human approval:\n\n{held_lines}\n"
			"Held as a draft because the template change did not come from an authorized source "
			"(sync-claude-live-copies.yml provenance gate). Verify the diff, then mark ready or merge by hand.\n"
			+ (f"\n{safe_note}\n" if safe_note else "")
		)
		held_message = f"chore(.claude): HELD sync of live copies ({short_after})\n\n{held_lines}"
		number = _open_or_refresh_pr(
			repository, owner, held_branch, base, f"chore(.claude): HELD sync of live copies ({short_after})", held_body,
			draft=True, relatives=held_paths,
			push=lambda: _commit_and_push(root, held_branch, after, held_paths, previous_shas[held_branch], held_message),
		)
		if number is None:
			return None
		held_pr = number
	return held_pr


def _ascii(text: str, limit: int) -> str:
	return "".join(char for char in text if 32 <= ord(char) <= 126)[:limit]


def _auto_log(message: str) -> None:
	print(f"{AUTO_APPROVE_LOG_PREFIX} {message}", file=sys.stderr)


_AUTO_APPROVE_MODULE: object | None = None


def _auto_approve_module() -> object | None:
	"""Load scripts/claude_live_sync_auto_approve.py next to this script; None when it cannot load."""
	global _AUTO_APPROVE_MODULE
	if _AUTO_APPROVE_MODULE is None:
		try:
			spec = importlib.util.spec_from_file_location("claude_live_sync_auto_approve", Path(__file__).resolve().parent / "claude_live_sync_auto_approve.py")
			if spec is None or spec.loader is None:
				return None
			module = importlib.util.module_from_spec(spec)
			sys.modules.setdefault(spec.name, module)
			spec.loader.exec_module(module)
		except Exception:  # noqa: BLE001 - an unloadable gate keeps everything held
			return None
		_AUTO_APPROVE_MODULE = module
	return _AUTO_APPROVE_MODULE


def _auto_approve_switch() -> bool:
	# Unset, empty or `true` (any case) is on; `false` is off; anything else
	# is also off (holding is the safe direction) and says so.
	value = (os.environ.get(AUTO_APPROVE_SWITCH) or "").strip().lower()
	if value in ("", "true"):
		return True
	_auto_log(f"skip reason={'disabled' if value == 'false' else 'invalid_switch'}")
	return False


def _diff_summary(result: object, limit: int = 3) -> str:
	"""Up to `limit` added lines of one path's diff, from the tripwire line when set, as one ASCII line."""
	added: list[tuple[int, str]] = []
	number = 0
	in_hunk = False
	for line in result.diff.split("\n"):
		hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
		if hunk:
			number, in_hunk = int(hunk.group(1)), True
		elif in_hunk and line.startswith("+"):
			added.append((number, line[1:]))
			number += 1
		elif in_hunk and not line.startswith("-"):
			number += 1
	start = next((index for index, (line_number, _text) in enumerate(added) if result.line and line_number >= result.line), 0)
	# Untrusted template text: one line, printable ASCII, no segment separator.
	return " / ".join(_ascii(" ".join(text.split()), 60).replace("|", "/") for _number, text in added[start:start + limit])


def _held_detail(results: dict[str, object], review_segment: str = "") -> str:
	# Issue #10627: the alert names the tripwire or review reason plus a short
	# diff summary (the first added lines of the tripped, else first, path).
	segments: list[str] = []
	for relative, result in list(results.items())[:2]:
		segment = f"{LIVE_PREFIX}{relative} +{result.added}/-{result.removed} tripwire={result.rule or 'pass'}"
		if result.line:
			segment += f" line {result.line}"
		segments.append(segment)
	if review_segment:
		segments.append(review_segment)
	if results:
		relative, result = next(((path, item) for path, item in results.items() if item.rule), next(iter(results.items())))
		summary = _diff_summary(result)
		if summary:
			segments.append(f"diff {LIVE_PREFIX}{relative}: {summary}")
	return " | ".join(segments[:5])


def _review_dir_path() -> Path:
	configured = os.environ.get("CLAUDE_LIVE_SYNC_REVIEW_DIR")
	if configured:
		return Path(configured)
	return Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "claude-live-sync-review"


def _prepare_review_dir(root: Path) -> Path | None:
	review_dir = _review_dir_path()
	try:
		if review_dir.is_symlink():
			_auto_log("error reason=review_dir_symlink")
			return None
		resolved_root = root.resolve()
		resolved_dir = review_dir.resolve()
		if resolved_dir == resolved_root or resolved_dir in resolved_root.parents or resolved_root in resolved_dir.parents:
			_auto_log("error reason=review_dir_overlaps_checkout")
			return None
		if review_dir.exists():
			shutil.rmtree(review_dir)
		review_dir.mkdir(mode=0o700, parents=True)
		os.chmod(review_dir, 0o700)
		(review_dir / "bundle").mkdir(mode=0o700)
	except OSError:
		_auto_log("error reason=review_dir_unavailable")
		return None
	return review_dir


def _sha256_file(path: Path) -> str:
	return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_review_bundle(
	root: Path, review_dir: Path, results: dict[str, object], *, before: str, after: str, branch: str, base: str,
	authorized: list[str], held: dict[str, tuple[str, str, str]], previous_shas: dict[str, str],
) -> None:
	manifest: list[dict[str, object]] = []
	paths_state: dict[str, dict[str, str]] = {}
	for index, (relative, result) in enumerate(results.items()):
		diff_file = f"{index:03d}.diff"
		(review_dir / "bundle" / diff_file).write_text(result.diff, encoding="utf-8")
		manifest.append({"path": relative, "diff": diff_file, "added": result.added, "removed": result.removed})
		paths_state[relative] = {
			"template_sha256": _sha256_file(root / TEMPLATE_PREFIX / relative),
			"live_sha256": _sha256_file(root / LIVE_PREFIX / relative),
			"diff_sha256": hashlib.sha256(result.diff.encode("utf-8")).hexdigest(),
			"diff": diff_file,
		}
	(review_dir / "bundle" / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
	state = {
		"schema": REVIEW_STATE_SCHEMA, "before": before, "after": after, "branch": branch, "base": base,
		"authorized": list(authorized), "held": {relative: list(entry) for relative, entry in held.items()},
		"previous_shas": dict(previous_shas), "paths": paths_state,
	}
	(review_dir / "state.json").write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")


def _auto_approve_gate(
	root: Path, before: str, after: str, *, branch: str, base: str, authorized: list[str],
	held: dict[str, tuple[str, str, str]], previous_shas: dict[str, str],
) -> tuple[bool, str, str]:
	"""Run the tripwires on held paths. Returns (deferred, held PR note, held detail)."""
	if not _auto_approve_switch():
		return False, "", ""
	helper = _auto_approve_module()
	if helper is None:
		for relative in held:
			_auto_log(f"path={LIVE_PREFIX}{relative} tripwire=helper_unavailable review=skipped outcome=held")
		return False, "Auto-approval: tripwire=helper_unavailable", "tripwire=helper_unavailable"
	changed = changed_files(root, before, after)
	# Issue #10627 D5: a push that also changed the gate itself is held, and
	# an unknown change set counts as changed (fail closed).
	gate_changed = changed is None or any(path in changed for path in helper.GATE_PATHS)
	results = helper.evaluate_paths(root, list(held), gate_changed=gate_changed)
	tripped = [(relative, result) for relative, result in results.items() if result.rule]
	if tripped:
		for relative, result in results.items():
			helper.log_decision(relative, result.rule, "skipped", "held")
		relative, result = tripped[0]
		note = f"Auto-approval: tripwire={result.rule} path={LIVE_PREFIX}{relative}" + (f" line={result.line}" if result.line else "")
		return False, note, _held_detail(results)
	review_dir = _prepare_review_dir(root)
	if review_dir is not None:
		try:
			_write_review_bundle(
				root, review_dir, results, before=before, after=after, branch=branch, base=base,
				authorized=authorized, held=held, previous_shas=previous_shas,
			)
		except (OSError, ValueError, TypeError):
			_auto_log("error reason=review_bundle_write_failed")
			review_dir = None
	if review_dir is None:
		for relative in results:
			helper.log_decision(relative, None, "error", "held")
		segment = "review=error reason=review_dir_unavailable"
		return False, f"Auto-approval: {segment}", _held_detail(results, segment)
	output = os.environ.get("GITHUB_OUTPUT")
	if output:
		with open(output, "a", encoding="utf-8") as stream:
			stream.write("review_pending=true\n")
	_auto_log(f"review_pending paths={len(results)} authorized={len(authorized)}")
	return True, "", ""


def _post_auto_approve_comment(repository: str, number: int, short_after: str, approval: dict[str, object]) -> None:
	"""Record the auto-approval on the PR; a failure is logged, never fatal (the commit message keeps the record)."""
	lines = [
		AUTO_APPROVE_COMMENT_MARKER,
		f"Auto-approved `.claude/` live-copy sync after `{short_after}` (issue #10627).",
		"",
	]
	for relative, (added, removed) in approval.get("paths", {}).items():
		lines.append(f"- `{LIVE_PREFIX}{_ascii(relative, 200)}`: tripwire=pass (+{added}/-{removed})")
	lines.extend(["", "AI security review verdict: approve", "", "```text"])
	for reason in list(approval.get("reasons", []))[:5]:
		lines.append(_ascii(str(reason), 1000).replace("@", "(at)").replace("`", "")[:200])
	lines.append("```")
	try:
		_gh_json("-X", "POST", f"repos/{repository}/issues/{number}/comments", "-f", "body=" + "\n".join(lines) + "\n")
	except (subprocess.CalledProcessError, OSError, ValueError):
		_auto_log(f"comment pr={number} outcome=failed")
		return
	_auto_log(f"comment pr={number} outcome=posted")


def _load_review_state(root: Path, review_dir: Path) -> dict | None:
	try:
		if review_dir.is_symlink() or (review_dir / "state.json").is_symlink():
			return None
		state = json.loads((review_dir / "state.json").read_text(encoding="utf-8"))
		pairs = set(paired_paths(root))
	except (OSError, ValueError):
		return None
	if not isinstance(state, dict) or state.get("schema") != REVIEW_STATE_SCHEMA:
		return None
	before, after, branch, base = (state.get(key) for key in ("before", "after", "branch", "base"))
	if not isinstance(after, str) or not REVIEW_GUARD_SHA_RE.fullmatch(after):
		return None
	if not isinstance(before, str) or not re.fullmatch(r"[0-9a-f]{0,64}", before):
		return None
	if not isinstance(branch, str) or not isinstance(base, str) or not base or _unsafe_sync_branch(root, branch, base):
		return None
	authorized, held, previous, paths = (state.get(key) for key in ("authorized", "held", "previous_shas", "paths"))
	if not isinstance(authorized, list) or not all(isinstance(path, str) and path in pairs for path in authorized):
		return None
	if (
		not isinstance(held, dict) or not held
		or not all(
			path in pairs and isinstance(entry, list) and len(entry) == 3 and all(isinstance(item, str) for item in entry)
			for path, entry in held.items()
		)
		or set(authorized) & set(held)
	):
		return None
	if (
		not isinstance(previous, dict)
		or set(previous) != {branch, branch + HELD_BRANCH_SUFFIX}
		or not all(isinstance(sha, str) and (sha == "" or REVIEW_GUARD_SHA_RE.fullmatch(sha)) for sha in previous.values())
	):
		return None
	if not isinstance(paths, dict) or set(paths) != set(held):
		return None
	for entry in paths.values():
		if (
			not isinstance(entry, dict)
			or not all(isinstance(entry.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", entry[key]) for key in ("template_sha256", "live_sha256", "diff_sha256"))
			or not isinstance(entry.get("diff"), str)
			or not re.fullmatch(r"\d{3}\.diff", entry["diff"])
		):
			return None
	return state


def _bundle_matches(root: Path, review_dir: Path, state: dict, results: dict[str, object]) -> bool:
	try:
		if _git(root, "rev-parse", "HEAD", check=False).stdout.strip() != state["after"]:
			return False
		for relative, entry in state["paths"].items():
			result = results[relative]
			bundle_diff = review_dir / "bundle" / entry["diff"]
			if (
				result.rule
				or bundle_diff.is_symlink()
				or _sha256_file(root / TEMPLATE_PREFIX / relative) != entry["template_sha256"]
				or _sha256_file(root / LIVE_PREFIX / relative) != entry["live_sha256"]
				or hashlib.sha256(result.diff.encode("utf-8")).hexdigest() != entry["diff_sha256"]
				or _sha256_file(bundle_diff) != entry["diff_sha256"]
			):
				return False
	except (OSError, KeyError, subprocess.SubprocessError):
		return False
	return True


def _review_verdict(helper: object, review_dir: Path) -> tuple[str, str, list[str]]:
	try:
		if (review_dir / "review_result.json").is_symlink():
			return "error", "result_missing", []
		recorded = json.loads((review_dir / "review_result.json").read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return "error", "result_missing", []
	engine_rc = recorded.get("engine_rc") if isinstance(recorded, dict) else None
	if not isinstance(engine_rc, int) or isinstance(engine_rc, bool):
		return "error", "result_missing", []
	if engine_rc in (124, 137):
		return "error", "timeout", []
	if engine_rc != 0:
		return "error", "engine_failed", []
	reply = review_dir / "reply.txt"
	try:
		text = None if reply.is_symlink() else reply.read_bytes()[:REVIEW_REPLY_MAX_BYTES].decode("utf-8", errors="replace")
	except OSError:
		text = None
	return helper.parse_review_reply(text)


def sync_finish(root: Path, review_dir: Path) -> int:
	"""Publish a deferred sync after the review step (issue #10627)."""
	state = _load_review_state(root, review_dir)
	if state is None:
		log("error reason=bad_review_state")
		return 1
	repository = os.environ.get("GITHUB_REPOSITORY", "")
	if not repository or "/" not in repository:
		log("error reason=missing_repository")
		return 1
	held = {relative: (entry[0], entry[1], entry[2]) for relative, entry in state["held"].items()}
	authorized = list(state["authorized"])
	helper = _auto_approve_module()
	verdict, reason, reasons = "error", "helper_unavailable", []
	results: dict[str, object] = {}
	if helper is not None:
		results = helper.evaluate_paths(root, list(held))
		if _bundle_matches(root, review_dir, state, results):
			verdict, reason, reasons = _review_verdict(helper, review_dir)
		else:
			reason = "bundle_mismatch"
	approved = verdict == "approve"
	for relative in held:
		result = results.get(relative)
		rule = result.rule if result is not None else "helper_unavailable"
		_auto_log(f"path={LIVE_PREFIX}{relative} tripwire={rule or 'pass'} review={verdict} outcome={'approved' if approved else 'held'}")
	common = {"repository": repository, "branch": state["branch"], "base": state["base"], "after": state["after"], "previous_shas": state["previous_shas"]}
	if approved:
		approval = {"paths": {relative: (results[relative].added, results[relative].removed) for relative in held}, "reasons": reasons}
		held_pr = _publish(root, authorized=authorized + [relative for relative in held if relative not in authorized], held={}, approval=approval, **common)
		if held_pr is None:
			return 1
		_write_outputs(None, {}, auto_approved=True)
		return 0
	segment = f"review={verdict} reason={reason}"
	if reasons:
		# The reviewer's own words (untrusted model text): one ASCII line, no
		# mentions, code spans or segment separators, capped.
		said = _ascii("; ".join(str(item) for item in reasons[:3]), 160)
		segment += " reviewer: " + said.replace("@", "(at)").replace("`", "").replace("|", "/")
	held_pr = _publish(root, authorized=authorized, held=held, held_note=f"Auto-approval: {segment}", **common)
	if held_pr is None:
		return 1
	_write_outputs(held_pr or None, held, held_detail=_held_detail(results, segment) if results else segment)
	return 0


REVIEW_GUARD_MAX_PATHS = 200
REVIEW_GUARD_SHA_RE = re.compile(r"[0-9a-f]{40,64}")


class ReviewGuardError(Exception):
	"""Any review-guard failure; the caller falls back to today's push."""


def _review_guard_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
	result = subprocess.run(
		["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
		cwd=root, capture_output=True, check=False,
	)
	if result.returncode != 0:
		raise ReviewGuardError(f"git {args[0]} failed")
	return result


def _review_guard_tree_entry(root: Path, commit: str, path: str) -> tuple[str, str] | None:
	"""(mode, blob id) of path at commit, or None when absent (as `_blob_at` in tests/claude_template_drift.py)."""
	output = _review_guard_git(root, "ls-tree", "-z", commit, "--", path).stdout
	if not output:
		return None
	entry = output.split(b"\0", 1)[0].decode("utf-8", "replace")
	meta, separator, name = entry.partition("\t")
	parts = meta.split()
	if not separator or name != path or len(parts) != 3 or parts[1] != "blob":
		raise ReviewGuardError("unexpected tree entry")
	return parts[0], parts[2]


def _review_guard_valid_path(path: str) -> bool:
	return (
		path.startswith(TEMPLATE_PREFIX)
		and len(path) > len(TEMPLATE_PREFIX)
		and not path.startswith("/")
		and ".." not in Path(path).parts
		and all(32 <= ord(char) < 127 for char in path)
	)


def review_twin_guard(root: Path, reviewed_head: str, base: str, skip_follow: bool = False) -> list[str]:
	"""Templates whose worktree edit would leave a once-identical, PR-changed twin pair different (issue #10386).

	A template is listed only when its pair is not allowlisted as divergent,
	was identical (mode and blob) at the reviewed head, the PR changed the live
	twin (base...reviewed_head), and the worktree copies now differ in
	presence, content or exec bit (the `mismatched()` rule). A live twin that is
	absent, already differed, or is untouched by the PR (the #8405 pending-sync
	case) is never listed. Raises ReviewGuardError on any error.
	"""
	if not REVIEW_GUARD_SHA_RE.fullmatch(reviewed_head) or not REVIEW_GUARD_SHA_RE.fullmatch(base):
		raise ReviewGuardError("invalid commit id")
	for commit in (reviewed_head, base):
		_review_guard_git(root, "cat-file", "-e", f"{commit}^{{commit}}")
	if (root / LIVE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).parent.is_symlink():
		raise ReviewGuardError("unsafe symlink root")
	allowlist = root / ALLOWLIST_PATH
	if allowlist.is_symlink():
		raise ReviewGuardError("unsafe allowlist symlink")
	try:
		divergent = load_divergent(root) if allowlist.exists() else set()
	except (OSError, ValueError) as exc:
		raise ReviewGuardError("invalid divergence allowlist") from exc
	raw = _review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", reviewed_head, "--", TEMPLATE_PREFIX).stdout
	candidates = [item.decode("utf-8", "replace") for item in raw.split(b"\0") if item]
	if len(candidates) > REVIEW_GUARD_MAX_PATHS:
		raise ReviewGuardError("too many template edits")
	withheld: list[str] = []
	for path in candidates:
		if not _review_guard_valid_path(path):
			raise ReviewGuardError("invalid template path")
		relative = path[len(TEMPLATE_PREFIX):]
		for part in (Path(relative), *Path(relative).parents):
			if (root / LIVE_PREFIX / part).is_symlink() or (root / TEMPLATE_PREFIX / part).is_symlink():
				raise ReviewGuardError("unsafe symlink")
		if relative in divergent:
			continue
		# Issue #12798: follow-normalize owns follow-class pairs.
		if skip_follow and live_path_class(relative, divergent) == "follow":
			continue
		template_entry = _review_guard_tree_entry(root, reviewed_head, TEMPLATE_PREFIX + relative)
		live_entry = _review_guard_tree_entry(root, reviewed_head, LIVE_PREFIX + relative)
		if template_entry is None or live_entry is None or template_entry != live_entry:
			continue
		if not _review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", f"{base}...{reviewed_head}", "--", LIVE_PREFIX + relative).stdout:
			continue
		template_file = root / TEMPLATE_PREFIX / relative
		live_file = root / LIVE_PREFIX / relative
		if (
			not template_file.is_file()
			or not live_file.is_file()
			or not filecmp.cmp(template_file, live_file, shallow=False)
			or (template_file.stat().st_mode & 0o111) != (live_file.stat().st_mode & 0o111)
		):
			withheld.append(path)
			log(f"review_guard path={path} action=withhold")
	return withheld


def review_implementer_mirror_pairs(root: Path, reviewed_head: str, base: str, base_tip: str = "", skip_follow: bool = False) -> list[str]:
	"""Templates the PR changed while leaving a once-identical live copy behind (issue #12205).

	The review commit step mirrors these like the review editor's own template
	edits (#11344). A template `workflow-templates/.claude/<rel>` is listed only
	when the pair is not allowlisted as divergent, the PR (merge base of <base>
	and <reviewed_head> .. <reviewed_head>) changed the template but not
	`.claude/<rel>`, the pair was identical (mode and blob) at the merge base,
	the pair is identical at <base> and at <base_tip> (when given) with the
	live entry unchanged since the merge base, and the worktree copies now
	differ in content or exec bit. Raises ReviewGuardError on any error; the
	caller then mirrors nothing (today's behaviour).
	"""
	commits = [reviewed_head, base] + ([base_tip] if base_tip else [])
	if any(not REVIEW_GUARD_SHA_RE.fullmatch(commit) for commit in commits):
		raise ReviewGuardError("invalid commit id")
	for commit in commits:
		_review_guard_git(root, "cat-file", "-e", f"{commit}^{{commit}}")
	if (root / LIVE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).parent.is_symlink():
		raise ReviewGuardError("unsafe symlink root")
	allowlist = root / ALLOWLIST_PATH
	if allowlist.is_symlink():
		raise ReviewGuardError("unsafe allowlist symlink")
	try:
		divergent = load_divergent(root) if allowlist.exists() else set()
	except (OSError, ValueError) as exc:
		raise ReviewGuardError("invalid divergence allowlist") from exc
	merge_base = _review_guard_git(root, "merge-base", base, reviewed_head).stdout.decode("utf-8", "replace").strip()
	if not REVIEW_GUARD_SHA_RE.fullmatch(merge_base):
		raise ReviewGuardError("invalid merge base")
	raw = _review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", merge_base, reviewed_head, "--", TEMPLATE_PREFIX).stdout
	candidates = [item.decode("utf-8", "replace") for item in raw.split(b"\0") if item]
	if len(candidates) > REVIEW_GUARD_MAX_PATHS:
		raise ReviewGuardError("too many template edits")
	listed: list[str] = []
	for path in candidates:
		if not _review_guard_valid_path(path):
			raise ReviewGuardError("invalid template path")
		relative = path[len(TEMPLATE_PREFIX):]
		for part in (Path(relative), *Path(relative).parents):
			if (root / LIVE_PREFIX / part).is_symlink() or (root / TEMPLATE_PREFIX / part).is_symlink():
				raise ReviewGuardError("unsafe symlink")
		if relative in divergent:
			continue
		if skip_follow and live_path_class(relative, divergent) == "follow":
			continue
		live_path = LIVE_PREFIX + relative
		if _review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", merge_base, reviewed_head, "--", live_path).stdout:
			continue
		live_at_merge_base = _review_guard_tree_entry(root, merge_base, live_path)
		template_at_merge_base = _review_guard_tree_entry(root, merge_base, path)
		if live_at_merge_base is None or template_at_merge_base != live_at_merge_base:
			continue
		base_side_ok = True
		for commit in commits[1:]:
			live_entry = _review_guard_tree_entry(root, commit, live_path)
			if live_entry != live_at_merge_base or _review_guard_tree_entry(root, commit, path) != live_entry:
				base_side_ok = False
				break
		if not base_side_ok:
			continue
		template_file = root / TEMPLATE_PREFIX / relative
		live_file = root / LIVE_PREFIX / relative
		if not template_file.is_file() or not live_file.is_file():
			continue
		if (
			not filecmp.cmp(template_file, live_file, shallow=False)
			or (template_file.stat().st_mode & 0o111) != (live_file.stat().st_mode & 0o111)
		):
			listed.append(path)
			log(f"review_implementer_mirror path={path} action=mirror")
	return listed


FOLLOW_SYNC_BRANCHES = (DEFAULT_SYNC_BRANCH, DEFAULT_SYNC_BRANCH + HELD_BRANCH_SUFFIX)
FOLLOW_PHASES = ("implement", "review")

# (content, owner exec bit) of one file, or None when absent.
FollowState = typing.Optional[typing.Tuple[bytes, bool]]


def _follow_worktree_state(path: Path) -> FollowState:
	if path.is_symlink():
		raise ReviewGuardError("unsafe symlink")
	if not path.exists():
		return None
	if not path.is_file():
		raise ReviewGuardError("not a regular file")
	return path.read_bytes(), bool(path.stat().st_mode & 0o100)


def _follow_commit_state(root: Path, commit: str, path: str) -> FollowState:
	entry = _blob_at(root, commit, path)
	if entry is None:
		return None
	mode, content = entry
	if mode not in ("100644", "100755"):
		raise ReviewGuardError("unsupported tree entry mode")
	return content, mode == "100755"


def _follow_write(path: Path, state: FollowState) -> None:
	"""Set <path> to <state>: atomic replace (never through a symlink) or unlink."""
	if path.is_symlink():
		raise ReviewGuardError("unsafe symlink")
	if state is None:
		if path.exists():
			path.unlink()
		return
	content, executable = state
	path.parent.mkdir(parents=True, exist_ok=True)
	handle, temporary = tempfile.mkstemp(prefix=".claude-live-follow.", dir=path.parent)
	try:
		with os.fdopen(handle, "wb") as stream:
			stream.write(content)
		os.chmod(temporary, 0o755 if executable else 0o644)
		os.replace(temporary, path)
	except BaseException:
		try:
			os.unlink(temporary)
		except OSError:
			pass
		raise


def _follow_write_list(path_text: str, lines: list[str]) -> None:
	target = Path(path_text)
	if target.is_symlink():
		raise ReviewGuardError("unsafe paths-out symlink")
	target.parent.mkdir(parents=True, exist_ok=True)
	handle, temporary = tempfile.mkstemp(prefix=".claude-live-follow-paths.", dir=target.parent)
	try:
		with os.fdopen(handle, "w", encoding="utf-8") as stream:
			stream.write("".join(f"{line}\n" for line in lines))
		os.replace(temporary, target)
	except BaseException:
		try:
			os.unlink(temporary)
		except OSError:
			pass
		raise


def follow_normalize(
	root: Path, phase: str, base: str, reviewed_head: str = "", head_ref: str = "", head_repo: str = "",
	repository: str = "", paths_out: str = "",
) -> tuple[list[str], dict]:
	"""Move, never drop: put a commit's follow-class `.claude` edits on the template (issue #12798).

	Returns (stdout action lines, summary). For every follow-class pair the
	worktree or the PR changed since the merge base of <base> and the reviewed
	head: a live-only edit moves to the template when the pair was identical at
	the merge base (the live half goes back to its merge-base content), a
	live-only deletion is restored, a live-only edit to a pair that already
	differed at the merge base is left alone, and when both halves changed the
	template is kept and the live half restored. Review phase only, the stdout
	lines also name divergent live edits to admit (`admit .claude/<rel>`),
	guarded pairs edited alike to mirror (`mirror workflow-templates/.claude/<rel>`)
	and restored live paths that now differ from the reviewed head
	(`restored .claude/<rel>`). Every write is planned first; any failure puts
	every written file back and raises ReviewGuardError (the caller exits 2
	with empty stdout). Skips (summary outcome=skipped) change nothing.
	"""
	summary = {"phase": phase, "outcome": "skipped", "moved": 0, "restored": 0, "kept": 0, "reason": "none"}
	if phase not in FOLLOW_PHASES:
		raise ReviewGuardError("invalid phase")
	if not follow_after_merge_active(repository):
		summary["reason"] = "switch_off" if _follow_flag_off(os.environ.get(FOLLOW_SWITCH, "")) else "not_sync_repository"
		return [], summary
	# An empty head repository counts as this one here: skipping only falls
	# back to today's twin guard, it relaxes nothing.
	if head_ref in FOLLOW_SYNC_BRANCHES and (not head_repo or not is_foreign_head_repo(head_repo, repository)):
		summary["reason"] = "sync_branch"
		return [], summary
	reviewed_head = reviewed_head or _review_guard_git(root, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode("ascii", "replace").strip()
	if not REVIEW_GUARD_SHA_RE.fullmatch(reviewed_head) or not REVIEW_GUARD_SHA_RE.fullmatch(base):
		raise ReviewGuardError("invalid commit id")
	for commit in (reviewed_head, base):
		_review_guard_git(root, "cat-file", "-e", f"{commit}^{{commit}}")
	if (root / LIVE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).is_symlink() or (root / TEMPLATE_PREFIX).parent.is_symlink():
		raise ReviewGuardError("unsafe symlink root")
	allowlist = root / ALLOWLIST_PATH
	if allowlist.is_symlink():
		raise ReviewGuardError("unsafe allowlist symlink")
	try:
		divergent = load_divergent(root) if allowlist.exists() else set()
	except (OSError, ValueError) as exc:
		raise ReviewGuardError("invalid divergence allowlist") from exc
	merge_base = _review_guard_git(root, "merge-base", base, reviewed_head).stdout.decode("ascii", "replace").strip()
	if not REVIEW_GUARD_SHA_RE.fullmatch(merge_base):
		raise ReviewGuardError("invalid merge base")
	roots = (LIVE_PREFIX.rstrip("/"), TEMPLATE_PREFIX.rstrip("/"))
	raw = b"\0".join((
		_review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", reviewed_head, "--", *roots).stdout,
		_review_guard_git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *roots).stdout,
		_review_guard_git(root, "diff", "--no-renames", "--name-only", "-z", merge_base, reviewed_head, "--", *roots).stdout,
	))
	relatives: set[str] = set()
	for item in raw.split(b"\0"):
		if not item:
			continue
		path = item.decode("utf-8", "replace")
		if path.startswith(TEMPLATE_PREFIX):
			relative = path[len(TEMPLATE_PREFIX):]
		elif path.startswith(LIVE_PREFIX):
			relative = path[len(LIVE_PREFIX):]
		else:
			raise ReviewGuardError("unexpected path")
		if not _premerge_safe_path(relative) or relative.startswith("/"):
			raise ReviewGuardError("invalid path")
		relatives.add(relative)
	if len(relatives) > REVIEW_GUARD_MAX_PATHS:
		raise ReviewGuardError("too many paths")
	for relative in relatives:
		for part in (Path(relative), *Path(relative).parents):
			if (root / LIVE_PREFIX / part).is_symlink() or (root / TEMPLATE_PREFIX / part).is_symlink():
				raise ReviewGuardError("unsafe symlink")
	writes: dict[Path, FollowState] = {}
	live_written: list[str] = []
	per_path: list[tuple[str, str]] = []
	admit: list[str] = []
	mirror: list[str] = []
	for relative in sorted(relatives):
		template_file = root / TEMPLATE_PREFIX / relative
		live_file = root / LIVE_PREFIX / relative
		template_now = _follow_worktree_state(template_file)
		live_now = _follow_worktree_state(live_file)
		path_class = live_path_class(relative, divergent)
		if path_class == "follow":
			template_base = _follow_commit_state(root, merge_base, TEMPLATE_PREFIX + relative)
			live_base = _follow_commit_state(root, merge_base, LIVE_PREFIX + relative)
			if live_now == live_base:
				continue  # template-only change (or nothing): the live copy follows after the merge
			if template_now != template_base:
				if template_now is None and live_now is None:
					per_path.append(("kept_both_deleted", relative))
					summary["kept"] += 1
					continue
				writes[live_file] = live_base
				live_written.append(relative)
				per_path.append(("template_wins" if template_now != live_now else "restored", relative))
				summary["restored"] += 1
			elif live_now is None:
				writes[live_file] = live_base
				live_written.append(relative)
				per_path.append(("restored_deletion", relative))
				summary["restored"] += 1
			elif template_base == live_base and phase == "implement":
				# The implement commit's scope guards match staged paths
				# literally, so a move would stage a template path the issue's
				# grant or files_touched may not list. Keep the live-only edit
				# where it is (the commit runs as before this rule); the first
				# review round's normalize moves it (it diffs the merge base).
				per_path.append(("kept_live_only", relative))
				summary["kept"] += 1
			elif template_base == live_base:
				writes[template_file] = live_now
				writes[live_file] = live_base
				live_written.append(relative)
				per_path.append(("moved", relative))
				summary["moved"] += 1
			else:
				per_path.append(("kept_pair_differed_at_base", relative))
				summary["kept"] += 1
			continue
		if phase != "review":
			continue
		live_head = _follow_commit_state(root, reviewed_head, LIVE_PREFIX + relative)
		if path_class == "divergent":
			if live_now != live_head:
				admit.append(LIVE_PREFIX + relative)
				per_path.append(("admit", relative))
			continue
		if relative in divergent:
			continue  # guarded but allowlisted (settings.json): today's rule
		template_head = _follow_commit_state(root, reviewed_head, TEMPLATE_PREFIX + relative)
		if (
			template_now is not None and template_now == live_now
			and (template_now != template_head or live_now != live_head)
			and template_head is not None and template_head == live_head
		):
			mirror.append(TEMPLATE_PREFIX + relative)
			per_path.append(("mirror", relative))
	snapshots: dict[Path, FollowState] = {}
	try:
		for target in writes:
			snapshots[target] = _follow_worktree_state(target)
		for target, state in writes.items():
			_follow_write(target, state)
		restored_lines: list[str] = []
		if phase == "review":
			for relative in live_written:
				if _follow_worktree_state(root / LIVE_PREFIX / relative) != _follow_commit_state(root, reviewed_head, LIVE_PREFIX + relative):
					restored_lines.append(LIVE_PREFIX + relative)
		if paths_out:
			lagging: list[str] = []
			for relative in sorted(relatives):
				if live_path_class(relative, divergent) != "follow":
					continue
				template_now = _follow_worktree_state(root / TEMPLATE_PREFIX / relative)
				if (
					template_now != _follow_worktree_state(root / LIVE_PREFIX / relative)
					and template_now != _follow_commit_state(root, merge_base, TEMPLATE_PREFIX + relative)
				):
					lagging.append(LIVE_PREFIX + relative)
			# A follow-class live copy that already lagged at the merge base
			# (a pending sync inherited from the base, unchanged by this PR)
			# lags here too. A scan error only leaves these out of the list.
			try:
				inherited_lag = [relative for relative in mismatched(root) if relative not in relatives]
			except (OSError, ValueError):
				inherited_lag = []
			for relative in inherited_lag:
				if _premerge_safe_path(relative) and live_path_class(relative, divergent) == "follow":
					lagging.append(LIVE_PREFIX + relative)
			_follow_write_list(paths_out, sorted(set(lagging)))
	except BaseException as exc:
		for target, state in snapshots.items():
			try:
				_follow_write(target, state)
			except (OSError, ReviewGuardError):
				pass
		if isinstance(exc, (OSError, ValueError, RuntimeError, ReviewGuardError)):
			raise ReviewGuardError(type(exc).__name__) from exc
		raise
	for action, relative in per_path:
		_follow_log(f"phase={phase} action={action} path={LIVE_PREFIX}{relative}")
	summary["outcome"] = "normalized" if writes else "clean"
	lines = [f"admit {path}" for path in admit] + [f"mirror {path}" for path in mirror] + [f"restored {path}" for path in sorted(set(restored_lines))]
	return lines, summary


PENDING_BASE_RE = re.compile(r"^[0-9a-f]{40,64}$")


def _drift_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
	"""git with fsmonitor and hooks off (moved from tests/claude_template_drift.py `_git`)."""
	return subprocess.run(
		["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
		cwd=root, capture_output=True, check=False,
	)


def _blob_at(root: Path, commit: str, path: str) -> tuple[str, bytes] | None:
	"""(mode, content) of path at commit, or None when it does not exist."""
	tree = _drift_git(root, "ls-tree", commit, "--", path)
	if tree.returncode != 0:
		raise RuntimeError("git ls-tree failed")
	line = tree.stdout.decode("utf-8", "replace").strip()
	if not line:
		return None
	mode = line.split(None, 1)[0]
	show = _drift_git(root, "show", f"{commit}:{path}")
	if show.returncode != 0:
		raise RuntimeError("git show failed")
	return mode, show.stdout


def _drifted_at(root: Path, commit: str, relative: str) -> bool:
	template = _blob_at(root, commit, TEMPLATE_PREFIX + relative)
	if template is None:
		return False
	return template != _blob_at(root, commit, LIVE_PREFIX + relative)


def pending_template_split(root: Path, base: str) -> tuple[set[str], set[str]]:
	"""(pr_caused, inherited) drift of the checkout at <root> against <base> (issue #10612).

	pr_caused: drifted paths (`mismatched`) whose template this checkout's
	`base...HEAD` changed, minus paths whose live copy it changed too (the
	#8405 both-changed state). inherited: the other drifted paths that were
	already drifted at <base>. Their union is what
	`tests/claude_template_drift.py::pending_template_paths` tolerates. Raises
	on any error, so every caller fails closed.
	"""
	if not isinstance(base, str) or not PENDING_BASE_RE.match(base):
		raise ValueError("invalid base commit")
	drift = set(mismatched(root))
	if not drift:
		return set(), set()
	diff = _drift_git(root, "diff", "--name-only", f"{base}...HEAD", "--", TEMPLATE_PREFIX, LIVE_PREFIX)
	if diff.returncode != 0:
		raise RuntimeError("git diff failed")
	diff_lines = diff.stdout.decode("utf-8", "replace").splitlines()
	changed = {line[len(TEMPLATE_PREFIX):] for line in diff_lines if line.startswith(TEMPLATE_PREFIX)}
	# `.claude/` is not a prefix of `workflow-templates/.claude/`, so a line
	# lands in at most one of the two sets.
	live_changed = {line[len(LIVE_PREFIX):] for line in diff_lines if line.startswith(LIVE_PREFIX)}
	pr_caused = {relative for relative in drift if relative in changed and relative not in live_changed}
	inherited = {relative for relative in drift if relative not in changed and _drifted_at(root, base, relative)}
	return pr_caused, inherited


PREMERGE_PATH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
PREMERGE_MAX_PATHS = 50
# The gate's pr_commits_truncated threshold (total_count >= 250).
PREMERGE_MAX_COMMITS = 250
PREMERGE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PREMERGE_GIT_TIMEOUT = 120
# Issue #11344: the review commit step mirrors a template edit to its live
# `.claude/` twin and names each mirrored path in one trailer line per path.
# The hold reads them from merge_base..head; a line that names no valid
# `.claude/<path>` fails closed (mirror_trailer_invalid).
MIRROR_TRAILER_RE = re.compile(r"^AI-Claude-Live-Mirror:(.*)$", re.MULTILINE)
MIRROR_MAX_PATHS = 500
MIRROR_RELEASE_COMMAND_RE = re.compile(r"^/release-claude-live[ \t]+([0-9A-Fa-f]{12}|[0-9A-Fa-f]{40})[ \t]*$")
MIRROR_RELEASE_SIG_MARKER = "<!-- ai-comment-sig:v1 "
MIRROR_RELEASE_PIPELINE_MARKER = "<!-- ai:"
MIRROR_RELEASE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _premerge_safe_path(path: str) -> bool:
	return bool(PREMERGE_PATH_RE.match(path)) and ".." not in path.split("/") and ".." not in path


def _premerge_git(git_dir: str, *args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", f"--git-dir={git_dir}", *args],
		capture_output=True, text=True, check=False, timeout=PREMERGE_GIT_TIMEOUT,
	)


def _premerge_provenance_commits(git_dir: str, head: str, paths: list[str]) -> dict[str, set[str] | str] | None:
	"""Per path, the template commits the post-merge sync would vouch for, as `_template_commits` counts them.

	For each path: the template commits in `<last live-copy commit>..head`
	(or all of head's history when the live copy never existed). The value is
	that set, or "shallow" when the fetched history stops before what must be
	counted: the last live-copy commit is a shallow boundary, or a boundary
	commit is in the counted range (in shallow history a boundary commit
	appears to add every file it carries, so a template older than the
	boundary always lands on it; a template added after it counts fully).
	Returns None on a git error.
	"""
	shallow_file = Path(git_dir) / "shallow"
	try:
		boundaries = set(shallow_file.read_text(encoding="ascii").split()) if shallow_file.is_file() else set()
	except (OSError, ValueError):
		return None
	counts: dict[str, set[str] | str] = {}
	for path in paths:
		try:
			live = _premerge_git(git_dir, "--literal-pathspecs", "log", "-1", "--format=%H", head, "--", LIVE_PREFIX + path)
		except (OSError, subprocess.TimeoutExpired):
			return None
		live_sha = live.stdout.strip()
		if live.returncode != 0 or (live_sha and not PENDING_BASE_RE.match(live_sha)):
			return None
		if live_sha and live_sha in boundaries:
			counts[path] = "shallow"
			continue
		try:
			template = _premerge_git(
				git_dir, "--literal-pathspecs", "log", "--format=%H", f"{live_sha}..{head}" if live_sha else head, "--", TEMPLATE_PREFIX + path,
			)
		except (OSError, subprocess.TimeoutExpired):
			return None
		if template.returncode != 0:
			return None
		found = set(template.stdout.split())
		counts[path] = "shallow" if found & boundaries else found
	return counts


def _premerge_mirror_paths(git_dir: str, merge_base: str, head: str, messages: list[str]) -> tuple[list[str] | None, str]:
	"""Live paths (relative to `.claude/`) review mirror commits name that the PR still changes (issue #11344).

	Returns (paths, "") or (None, <error reason>). Every trailer line must name
	a `.claude/<path>` that passes `_premerge_safe_path` (mirror_trailer_invalid
	otherwise); more than MIRROR_MAX_PATHS distinct paths is
	mirror_trailers_truncated; a git failure is diff_failed. A path the PR's
	diff against the merge base no longer changes is dropped. Trailers only add
	holds: a forged line can never clear one.
	"""
	named: set[str] = set()
	for message in messages:
		for match in MIRROR_TRAILER_RE.finditer(message):
			value = match.group(1).strip()
			if not value.startswith(LIVE_PREFIX):
				return None, "mirror_trailer_invalid"
			relative = value[len(LIVE_PREFIX):]
			if not _premerge_safe_path(relative):
				return None, "mirror_trailer_invalid"
			named.add(relative)
			if len(named) > MIRROR_MAX_PATHS:
				return None, "mirror_trailers_truncated"
	kept: list[str] = []
	for relative in sorted(named):
		try:
			changed = _premerge_git(git_dir, "--literal-pathspecs", "diff", "--name-only", f"{merge_base}...{head}", "--", LIVE_PREFIX + relative)
		except (OSError, subprocess.TimeoutExpired):
			return None, "diff_failed"
		if changed.returncode != 0:
			return None, "diff_failed"
		if changed.stdout.strip():
			kept.append(relative)
	return kept, ""


def _premerge_mirror_held(result: dict, mirrored: list[str]) -> dict:
	result.update(outcome="held", reason="review_mirror_commit", paths=mirrored[:PREMERGE_MAX_PATHS], mirror=True)
	if len(mirrored) > PREMERGE_MAX_PATHS:
		result["omitted"] = len(mirrored) - PREMERGE_MAX_PATHS
	return result


def _mirror_release_trusted(item: dict) -> bool:
	user = item.get("user")
	if not isinstance(user, dict):
		return False
	login = user.get("login")
	return (
		user.get("type") == "User"
		and isinstance(login, str) and bool(login) and not login.endswith("[bot]")
		and item.get("author_association") in TRUSTED_AUTHOR_ASSOCIATIONS
	)


def mirror_release(head: str, reviews: object, comments: object, *, auto: dict | None = None) -> dict:
	"""Whether the review-mirror `.claude` hold on <head> is released (issues #11344, #12257).

	Release by review: an APPROVED review whose commit_id is <head>, from a
	`User` (login not ending in `[bot]`) with OWNER/MEMBER/COLLABORATOR
	association. Release by command: a comment from the same kind of author
	whose first line (leading whitespace stripped) is exactly
	`/release-claude-live <sha>`, where <sha> is <head> or its 12-character
	prefix (case-folded). A comment carrying a pipeline signature line
	(`<!-- ai-comment-sig:v1 `), any `<!-- ai:` marker, or posted through an
	app never counts as a person's release. Raises ValueError on malformed input.

	Release by the pre-merge check (issue #12257, `via=auto_check`), only when
	`auto` ({git_dir, base, repository, pr}) is given: see `_auto_check_release`.
	Both person routes are checked first and are unchanged.
	"""
	if not isinstance(head, str) or not MIRROR_RELEASE_SHA_RE.match(head):
		raise ValueError("invalid head")
	if not isinstance(reviews, list) or not isinstance(comments, list):
		raise ValueError("reviews and comments must be arrays")
	for review in reviews:
		if not isinstance(review, dict):
			continue
		if review.get("state") == "APPROVED" and review.get("commit_id") == head and _mirror_release_trusted(review):
			return {"released": True, "via": "review"}
	for comment in comments:
		if not isinstance(comment, dict) or not _mirror_release_trusted(comment):
			continue
		if comment.get("performed_via_github_app") is not None:
			continue
		body = comment.get("body")
		if not isinstance(body, str):
			continue
		if MIRROR_RELEASE_SIG_MARKER in body or MIRROR_RELEASE_PIPELINE_MARKER in body:
			continue
		first_line = body.lstrip().split("\n", 1)[0].rstrip("\r")
		match = MIRROR_RELEASE_COMMAND_RE.match(first_line)
		if not match:
			continue
		argument = match.group(1).lower()
		if argument == head or argument == head[:12]:
			return {"released": True, "via": "command"}
	if auto is not None:
		released, reason = _auto_check_release(head, comments, auto)
		log(f"mirror_release auto_check={reason}")
		if released:
			return {"released": True, "via": "auto_check"}
	return {"released": False, "via": "none"}


# Issue #12257: the pre-merge `.claude` live-copy check. The review step
# (scripts/review_autofix_step_claude_live_premerge_check.sh) runs the
# post-merge tripwires and AI review (scripts/claude_live_sync_auto_approve.py)
# on a head held as review_mirror_commit and records the verdict in one PR
# comment per head whose first line is the marker below. The `sig` is the
# comment HMAC (scripts/comment_signature.py) over the record fields, bound to
# the repository and PR the verifier knows; `mirror_release` accepts an
# `approve` record as a third release route only after recomputing the paths,
# the diff digest and the tripwires on the same head.
AUTO_CHECK_MARKER_PREFIX = "<!-- ai:claude-live-premerge-check:v1 "
AUTO_CHECK_MARKER_RE = re.compile(
	r"^<!-- ai:claude-live-premerge-check:v1 pr=(?P<pr>[1-9][0-9]{0,9}) head=(?P<head>[0-9a-f]{40}) "
	r"verdict=(?P<verdict>approve|hold) reason=(?P<reason>[a-z0-9_]{1,64}) paths=(?P<paths>[A-Za-z0-9._/,-]{0,12000}) "
	r"diff_sha256=(?P<digest>[0-9a-f]{64}) sig=(?P<sig>[0-9a-f]{64}) -->$"
)
AUTO_CHECK_SIGNER = "claude-live-premerge-check"
AUTO_CHECK_SECRET_ENV = "AI_COMMENT_SIGNING_SECRET"
AUTO_CHECK_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")

_COMMENT_SIGNATURE_MODULE: object | None = None


def _comment_signature_module() -> object | None:
	"""Load scripts/comment_signature.py next to this script; None when it cannot load."""
	global _COMMENT_SIGNATURE_MODULE
	if _COMMENT_SIGNATURE_MODULE is None:
		try:
			spec = importlib.util.spec_from_file_location("comment_signature_claude_live", Path(__file__).resolve().parent / "comment_signature.py")
			if spec is None or spec.loader is None:
				return None
			module = importlib.util.module_from_spec(spec)
			sys.modules.setdefault(spec.name, module)
			spec.loader.exec_module(module)
		except Exception:  # noqa: BLE001 - an unloadable signer releases nothing
			return None
		_COMMENT_SIGNATURE_MODULE = module
	return _COMMENT_SIGNATURE_MODULE


def _premerge_git_bytes(git_dir: str, *args: str) -> subprocess.CompletedProcess[bytes]:
	return subprocess.run(
		["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", f"--git-dir={git_dir}", *args],
		capture_output=True, check=False, timeout=PREMERGE_GIT_TIMEOUT,
	)


def _premerge_tree_entry(git_dir: str, commit: str, path: str) -> tuple[str, str, str] | None:
	"""(mode, type, sha) of <path> at <commit>, ("", "", "") when absent; None on a git error."""
	listing = _premerge_git_bytes(git_dir, "--literal-pathspecs", "ls-tree", "-z", commit, "--", path)
	if listing.returncode != 0:
		return None
	for record in listing.stdout.split(b"\0"):
		if not record:
			continue
		meta, _sep, name = record.partition(b"\t")
		parts = meta.decode("ascii", "replace").split()
		if name.decode("utf-8", "replace") == path and len(parts) == 3:
			return parts[0], parts[1], parts[2]
	return "", "", ""


def _premerge_names(git_dir: str, merge_base: str, head: str, *pathspec: str) -> set[str] | None:
	# --no-renames: a rename lists both its source and its destination, like
	# the module's other name-only diffs (a template renamed out of the tree
	# must still count as a changed template path).
	changed = _premerge_git_bytes(git_dir, "--literal-pathspecs", "diff", "--no-renames", "--name-only", "-z", f"{merge_base}...{head}", "--", *pathspec)
	if changed.returncode != 0:
		return None
	return {name.decode("utf-8", "replace") for name in changed.stdout.split(b"\0") if name}


def auto_check_digest(paths: list[str], results: dict[str, object]) -> str:
	"""SHA-256 over the sorted paths of `path NUL diff NUL` (the reviewed diff)."""
	digest = hashlib.sha256()
	for relative in sorted(paths):
		result = results.get(relative)
		digest.update(relative.encode("utf-8") + b"\0" + (getattr(result, "diff", "") or "").encode("utf-8") + b"\0")
	return digest.hexdigest()


def _premerge_divergent_at(git_dir: str, commit: str) -> set[str] | None:
	"""The divergence allowlist at <commit>, or None when it cannot be read (no follow exemption)."""
	try:
		shown = _premerge_git(git_dir, "show", f"{commit}:{ALLOWLIST_PATH}")
		if shown.returncode != 0:
			return None
		data = json.loads(shown.stdout)
	except (OSError, subprocess.TimeoutExpired, ValueError):
		return None
	divergent = data.get("divergent") if isinstance(data, dict) else None
	if not isinstance(divergent, dict) or any(not isinstance(key, str) for key in divergent):
		return None
	return set(divergent)


def premerge_auto_inputs(git_dir: str, base: str, head: str, follow_exempt: bool = False) -> dict:
	"""The pre-merge check's deterministic inputs for one head (issue #12257).

	Returns {"ok", "reason", "hold", "merge_base", "paths", "results",
	"diff_sha256", "gate_changed"}. `ok` False (with `reason`) is an error:
	git, helper or OS failure, nothing is recorded. With `ok` True, `hold` is
	"" when every check passed, else the content reason (extra_live_path,
	extra_template_path, live_template_mismatch, symlink or too_many_paths;
	recorded as a `hold`)
	or the first tripwire rule. The checks: every mirrored path
	(`_premerge_mirror_paths`) is the only kind of `.claude/` change in
	merge_base...head (extra_live_path), and every changed template path is a
	mirrored path (extra_template_path); the head's live copy and template are
	the same blob and mode (live_template_mismatch; mode 120000 is symlink);
	then `evaluate_paths` compares the merge-base live copy (as the live side)
	with the head content (as the template side) in a private temporary tree,
	with gate_changed when the PR changes a GATE_PATHS file.
	"""
	result: dict = {"ok": False, "reason": "", "hold": "", "merge_base": "", "paths": [], "results": {}, "diff_sha256": "", "gate_changed": False}
	if not isinstance(base, str) or not isinstance(head, str) or not PENDING_BASE_RE.match(base) or not MIRROR_RELEASE_SHA_RE.match(head):
		result["reason"] = "invalid_input"
		return result
	helper = _auto_approve_module()
	if helper is None:
		result["reason"] = "helper_unavailable"
		return result
	root: str | None = None
	try:
		merge_base = _premerge_git(git_dir, "merge-base", base, head)
		merge_base_sha = merge_base.stdout.strip() if merge_base.returncode == 0 else ""
		if not PENDING_BASE_RE.match(merge_base_sha):
			result["reason"] = "merge_base_unavailable"
			return result
		result["merge_base"] = merge_base_sha
		commit_log = _premerge_git(git_dir, "log", "--format=%x1e%B", f"{merge_base_sha}..{head}")
		if commit_log.returncode != 0:
			result["reason"] = "commits_unavailable"
			return result
		mirrored, mirror_error = _premerge_mirror_paths(git_dir, merge_base_sha, head, commit_log.stdout.split("\x1e")[1:])
		if mirror_error or mirrored is None:
			result["reason"] = mirror_error or "diff_failed"
			return result
		if not mirrored:
			result["reason"] = "no_mirror_paths"
			return result
		paths = sorted(mirrored)
		result["paths"] = paths
		result["ok"] = True
		result["diff_sha256"] = auto_check_digest([], {})
		if len(paths) > PREMERGE_MAX_PATHS:
			result["hold"] = "too_many_paths"
			return result
		live_changed = _premerge_names(git_dir, merge_base_sha, head, LIVE_PREFIX)
		all_changed = _premerge_names(git_dir, merge_base_sha, head)
		if live_changed is None or all_changed is None:
			result.update(ok=False, reason="diff_failed")
			return result
		if {name[len(LIVE_PREFIX):] for name in live_changed if name.startswith(LIVE_PREFIX)} - set(paths) or any(not name.startswith(LIVE_PREFIX) for name in live_changed):
			result["hold"] = "extra_live_path"
			return result
		# Same rule on the template side: a template change that is not a
		# mirrored path is never in the reviewed diff, so the record could not
		# vouch for it (it stays held for a person, as before this check).
		extra_templates = {name[len(TEMPLATE_PREFIX):] for name in all_changed if name.startswith(TEMPLATE_PREFIX)} - set(paths)
		if extra_templates and follow_exempt:
			# Issue #12798: a follow-class template change is not in the
			# reviewed diff on purpose (its live copy follows after the merge).
			# An unreadable allowlist exempts nothing (fail closed).
			divergent_at_head = _premerge_divergent_at(git_dir, head)
			if divergent_at_head is not None:
				extra_templates = {relative for relative in extra_templates if live_path_class(relative, divergent_at_head) != "follow"}
		if extra_templates:
			result["hold"] = "extra_template_path"
			return result
		gate_paths = set(getattr(helper, "GATE_PATHS", ()))
		result["gate_changed"] = bool(all_changed & gate_paths) or not gate_paths
		root = tempfile.mkdtemp(prefix="claude-live-premerge-")
		for relative in paths:
			live_head = _premerge_tree_entry(git_dir, head, LIVE_PREFIX + relative)
			template_head = _premerge_tree_entry(git_dir, head, TEMPLATE_PREFIX + relative)
			live_base = _premerge_tree_entry(git_dir, merge_base_sha, LIVE_PREFIX + relative)
			if live_head is None or template_head is None or live_base is None:
				result.update(ok=False, reason="tree_unavailable")
				return result
			if "120000" in (live_head[0], template_head[0], live_base[0]):
				result["hold"] = "symlink"
				return result
			if live_head[1] != "blob" or live_head != template_head:
				result["hold"] = "live_template_mismatch"
				return result
			for prefix, entry in ((LIVE_PREFIX, live_base), (TEMPLATE_PREFIX, live_head)):
				if not entry[0]:
					continue  # absent side stays absent (file_added)
				if entry[1] != "blob":
					result["hold"] = "live_template_mismatch"
					return result
				blob = _premerge_git_bytes(git_dir, "cat-file", "blob", entry[2])
				if blob.returncode != 0:
					result.update(ok=False, reason="blob_unavailable")
					return result
				target = Path(root) / prefix / relative
				target.parent.mkdir(parents=True, exist_ok=True)
				target.write_bytes(blob.stdout)
				target.chmod(0o755 if entry[0] == "100755" else 0o644)
		results = helper.evaluate_paths(Path(root), paths, gate_changed=result["gate_changed"])
		result["results"] = results
		result["diff_sha256"] = auto_check_digest(paths, results)
		result["hold"] = next((item.rule for item in results.values() if item.rule), "")
		return result
	except (OSError, subprocess.TimeoutExpired, ValueError, UnicodeError):
		result.update(ok=False, reason="git_error", hold="")
		return result
	finally:
		if root is not None:
			shutil.rmtree(root, ignore_errors=True)


def _auto_check_canonical(pr: int, head: str, verdict: str, reason: str, paths: list[str], digest: str) -> str:
	return "\n".join((
		f"pr={int(pr)}", f"head={head}", f"verdict={verdict}", f"reason={reason}",
		f"paths={','.join(sorted(paths))}", f"diff_sha256={digest}",
	))


def auto_check_record_sig(secret: str, repository: str, pr: int, head: str, verdict: str, reason: str, paths: list[str], digest: str) -> str:
	"""HMAC of one record (comment_signature.signature over the canonical fields); raises when the signer cannot load."""
	signer = _comment_signature_module()
	if signer is None:
		raise ValueError("signer_unavailable")
	return signer.signature(secret, repository, int(pr), AUTO_CHECK_SIGNER, "Bot", _auto_check_canonical(pr, head, verdict, reason, paths, digest))


def auto_check_marker(secret: str, repository: str, pr: int, head: str, verdict: str, reason: str, paths: list[str], digest: str) -> str:
	sig = auto_check_record_sig(secret, repository, pr, head, verdict, reason, paths, digest)
	return (
		f"{AUTO_CHECK_MARKER_PREFIX}pr={int(pr)} head={head} verdict={verdict} reason={reason} "
		f"paths={','.join(sorted(paths))} diff_sha256={digest} sig={sig} -->"
	)


def _auto_check_text(text: object, limit: int) -> str:
	# Untrusted model or diff text in a PR comment: one ASCII line, no mention,
	# no code fence, no slash command.
	return _ascii(" ".join(str(text).split()), 1000).replace("@", "(at)").replace("`", "").replace("/", " ")[:limit]


def auto_check_record_body(
	secret: str, repository: str, pr: int, head: str, verdict: str, reason: str, paths: list[str], digest: str,
	results: dict[str, object], review_reasons: list[str] | None = None,
) -> str:
	"""The signed record comment: the marker line first, then a person-readable explanation."""
	lines = [
		auto_check_marker(secret, repository, pr, head, verdict, reason, paths, digest),
		f"Pre-merge `.claude/` live-copy check for head `{head[:12]}` (issue #12257): **{verdict}** ({reason}).",
		"",
	]
	for relative in sorted(paths):
		item = results.get(relative)
		if item is None:
			lines.append(f"- `{LIVE_PREFIX}{_ascii(relative, 200)}`: not compared")
			continue
		suffix = f" line {item.line}" if getattr(item, "line", None) else ""
		lines.append(f"- `{LIVE_PREFIX}{_ascii(relative, 200)}`: +{item.added}/-{item.removed}, tripwire={item.rule or 'pass'}{suffix}")
	if verdict == "approve":
		lines.extend(["", "The tripwires passed and the AI security review approved this head. The hold is released for this head only; a new push is checked again."])
	else:
		lines.extend(["", f"Held: {reason}. A maintainer can still release this head with an approving review or `/release-claude-live {head[:12]}`."])
		if results:
			detail = _auto_check_text(_held_detail(results), 600)
			if detail:
				lines.extend(["", "```text", detail, "```"])
	if review_reasons:
		lines.extend(["", "AI security review reasons:", "", "```text"])
		for item in list(review_reasons)[:5]:
			lines.append(_auto_check_text(item, 200))
		lines.append("```")
	return "\n".join(lines) + "\n"


def auto_check_records(comments: object, secret: str, repository: str, pr: int, head: str) -> list[dict]:
	"""Records for exactly (pr, head) whose signature verifies; others are ignored."""
	signer = _comment_signature_module()
	if not secret or signer is None or not isinstance(comments, list):
		return []
	records: list[dict] = []
	for comment in comments:
		if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
			continue
		first_line = comment["body"].lstrip().split("\n", 1)[0].rstrip("\r")
		match = AUTO_CHECK_MARKER_RE.match(first_line)
		if not match or int(match.group("pr")) != int(pr) or match.group("head") != head:
			continue
		paths = [item for item in match.group("paths").split(",") if item]
		if paths != sorted(paths) or not all(_premerge_safe_path(item) for item in paths):
			continue
		try:
			expected = auto_check_record_sig(
				secret, repository, int(pr), head, match.group("verdict"), match.group("reason"), paths, match.group("digest"),
			)
		except (ValueError, TypeError):
			continue
		if not hmac.compare_digest(expected, match.group("sig")):
			continue
		records.append({"verdict": match.group("verdict"), "reason": match.group("reason"), "paths": paths, "diff_sha256": match.group("digest")})
	return records


def _auto_check_release(head: str, comments: object, auto: dict) -> tuple[bool, str]:
	"""The `auto_check` release route of `mirror_release`; (released, reason). Every failure holds."""
	try:
		if not _auto_approve_switch():
			return False, "disabled"
		secret = os.environ.get(AUTO_CHECK_SECRET_ENV) or ""
		if not secret:
			return False, "signing_secret_unset"
		if _comment_signature_module() is None or _auto_approve_module() is None:
			return False, "helper_unavailable"
		repository = auto.get("repository")
		pr = auto.get("pr")
		if not isinstance(repository, str) or not PREMERGE_REPO_RE.match(repository) or not isinstance(pr, int) or pr <= 0:
			return False, "invalid_input"
		records = auto_check_records(comments, secret, repository, pr, head)
		if not records:
			return False, "no_record"
		if any(record["verdict"] != "approve" for record in records):
			return False, "hold_recorded"
		inputs = premerge_auto_inputs(str(auto.get("git_dir") or ""), str(auto.get("base") or ""), head)
		if not inputs["ok"]:
			return False, inputs["reason"] or "inputs_failed"
		if inputs["hold"] or inputs["gate_changed"]:
			return False, f"recheck_{inputs['hold'] or 'gate_changed_in_push'}"
		if any(getattr(item, "rule", "x") is not None for item in inputs["results"].values()) or sorted(inputs["results"]) != inputs["paths"]:
			return False, "recheck_tripwire"
		for record in records:
			if record["paths"] == inputs["paths"] and hmac.compare_digest(record["diff_sha256"], inputs["diff_sha256"]):
				return True, "released"
		return False, "record_mismatch"
	except Exception as exc:  # noqa: BLE001 - any failure is "not released"
		return False, f"exception_{type(exc).__name__}"


def premerge_hold(
	git_dir: str, base: str, head: str, head_ref: str, head_repo: str, repository: str,
	author_login: str = "", author_type: str = "", author_association: str = "",
	title: str = "",
) -> dict:
	"""Decide the pre-merge `.claude` live-copy hold for one open PR (issue #10612).

	Returns {"outcome": held|clear|exempt|error, "reason", "paths", "inherited"}.
	The provenance rule is the post-merge gate's own (`_commit_authorization`'s
	helpers): a PR is exempt only when the gate would authorize its copy-back,
	i.e. a same-repository, non-pipeline branch (`is_pipeline_head_ref`,
	`is_foreign_head_repo`) by a plain trusted author (`is_bot_author`,
	`is_untrusted_author`; a missing author field counts as refused) whose
	commits in merge_base..head carry no pipeline marker or squashed-PR subject
	and number fewer than PREMERGE_MAX_COMMITS (`pr_commit_subject_refusal`,
	read from the fetched history, no API call), whose template commits
	since each drifted path's live copy last changed (base-side commits
	included, walked per path over the PR-caused and inherited drifted paths
	as `_template_commits` / `_classify_paths` do after the merge, so an
	inherited path over the cap holds only itself) stay
	within the sync's provenance cap (`CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS`,
	default DEFAULT_MAX_PROVENANCE_COMMITS; the PR's commits are counted as a
	merge commit keeps them, so after a squash merge the check is stricter
	than the gate; a fetched history too shallow to count is held as
	`provenance_history_shallow`; the hold lifts once the live copies are
	pushed), and whose
	title (the squash-merge subject on main) carries no pipeline marker
	(`pipeline_commit_marker`; an empty title is not checked). Other PRs'
	merges that the post-merge run also counts are not seen here, so the
	exemption is the gate's rule for this PR's own history. A held result
	names at most PREMERGE_MAX_PATHS paths and then carries `omitted` (the
	number of held paths left out). The drift is `pending_template_split` on a
	temporary detached worktree of <head>, with the merge base of <base> and
	<head> as the base, so only drift this PR causes holds it. The PR content
	is data only: hooks and fsmonitor are off and no PR file is run.
	Issue #11344: a commit in merge_base..head carrying an
	`AI-Claude-Live-Mirror: .claude/<path>` trailer (the review loop mirrored a
	template edit to its live copy) holds the PR as `review_mirror_commit` with
	`mirror: true` for every path the PR still changes, whatever its branch or
	author; drift holds keep precedence. The caller releases it per head
	(`mirror_release`).
	"""
	result: dict = {"outcome": "error", "reason": "invalid_input", "paths": [], "inherited": 0}
	# Issue #12798: `pending_sync` is present whenever the follow rule applies
	# (absent with the switch off, so that output stays today's).
	follow_active = follow_after_merge_active(repository)
	if follow_active:
		result["pending_sync"] = []
	if (
		not isinstance(repository, str) or not PREMERGE_REPO_RE.match(repository) or ".." in repository
		or not isinstance(base, str) or not PENDING_BASE_RE.match(base)
		or not isinstance(head, str) or not PENDING_BASE_RE.match(head)
		or not isinstance(head_ref, str) or not head_ref or len(head_ref) > 255
		or any(not 32 < ord(char) < 127 for char in head_ref)
		or not isinstance(head_repo, str) or len(head_repo) > 200
		or any(not isinstance(field, str) or len(field) > 100 for field in (author_login, author_type, author_association))
		or not isinstance(title, str) or len(title) > 1024
		or not isinstance(git_dir, str) or not git_dir or not Path(git_dir).is_dir()
	):
		return result
	refusal = ""
	if is_pipeline_head_ref(head_ref):
		refusal = "pipeline_branch"
	elif is_foreign_head_repo(head_repo or None, repository):
		refusal = "foreign_head_repo"
	elif is_bot_author(author_type or None, author_login or None):
		refusal = "bot_author"
	elif is_untrusted_author(author_association or None):
		refusal = "untrusted_author"
	elif title and PIPELINE_MARKER_RE.match(title):
		refusal = "pipeline_commit_marker"
	try:
		merge_base = _premerge_git(git_dir, "merge-base", base, head)
	except (OSError, subprocess.TimeoutExpired):
		merge_base = None
	merge_base_sha = merge_base.stdout.strip() if merge_base is not None and merge_base.returncode == 0 else ""
	if not PENDING_BASE_RE.match(merge_base_sha):
		result["reason"] = "merge_base_unavailable"
		return result
	try:
		template_diff = _premerge_git(git_dir, "diff", "--name-only", f"{merge_base_sha}...{head}", "--", TEMPLATE_PREFIX)
	except (OSError, subprocess.TimeoutExpired):
		template_diff = None
	if template_diff is None or template_diff.returncode != 0:
		result["reason"] = "diff_failed"
		return result
	# Read for every PR (issue #11344), before the no_template_change return:
	# the review-mirror trailers hold pipeline and non-pipeline branches alike,
	# and a later round that restores the template still leaves the mirrored
	# live copy changed.
	try:
		commit_log = _premerge_git(git_dir, "log", "--format=%x1e%B", f"{merge_base_sha}..{head}")
	except (OSError, subprocess.TimeoutExpired):
		commit_log = None
	messages: list[str] = []
	mirrored: list[str] | None = []
	mirror_error = ""
	if commit_log is None or commit_log.returncode != 0:
		mirror_error = "commits_unavailable"
	else:
		messages = commit_log.stdout.split("\x1e")[1:]
		mirrored, mirror_error = _premerge_mirror_paths(git_dir, merge_base_sha, head, messages)
	if not template_diff.stdout.strip():
		if mirror_error:
			result["reason"] = mirror_error
			return result
		if mirrored:
			return _premerge_mirror_held(result, mirrored)
		result.update(outcome="clear", reason="no_template_change")
		return result
	if mirror_error and not refusal:
		result["reason"] = mirror_error
		return result
	# An already refused PR keeps its drift hold (and latch) when the log or
	# trailer read fails; with no drift to hold it, the error is returned
	# below (fail closed: unreadable trailers can never clear it).
	mirrored = mirrored or []
	if not refusal:
		if len(messages) >= PREMERGE_MAX_COMMITS:
			refusal = "pr_commits_truncated"
		for message in messages:
			if refusal:
				break
			refusal = pr_commit_subject_refusal(message.split("\n", 1)[0])
	cap = DEFAULT_MAX_PROVENANCE_COMMITS
	if not refusal:
		# The post-merge `_classify_paths` holds a path once the unique
		# template commits it must vouch for exceed this cap (same env var
		# and fallback), so an exemption above it would turn main red. The
		# count needs the drifted paths, so the drift check below always runs.
		try:
			cap = int(os.environ.get("CLAUDE_LIVE_SYNC_MAX_PROVENANCE_COMMITS", str(DEFAULT_MAX_PROVENANCE_COMMITS)))
		except ValueError:
			cap = DEFAULT_MAX_PROVENANCE_COMMITS
		if cap <= 0:
			cap = DEFAULT_MAX_PROVENANCE_COMMITS
	scratch = tempfile.mkdtemp(prefix="claude-live-copy-hold.", dir=os.environ.get("RUNNER_TEMP") or None)
	worktree = os.path.join(scratch, "tree")
	added = False
	try:
		try:
			added_result = _premerge_git(git_dir, "worktree", "add", "--detach", "--quiet", worktree, head)
		except (OSError, subprocess.TimeoutExpired):
			added_result = None
		if added_result is None or added_result.returncode != 0:
			result["reason"] = "worktree_failed"
			return result
		added = True
		try:
			pr_caused, inherited = pending_template_split(Path(worktree), merge_base_sha)
		except Exception as exc:  # noqa: BLE001 - any drift error fails closed
			# The type only (no message): the cause shows in the job log
			# without repository-derived text.
			log(f"premerge_hold drift_error type={type(exc).__name__}")
			result["reason"] = "drift_unavailable"
			return result
		# Issue #12798: follow-class drift no longer holds; the live copy
		# follows after the merge. It stays in the provenance walk below as a
		# non-own path: the post-merge `_classify_paths` spends the shared
		# commit budget on it too, so leaving it out could exempt a guarded
		# path here that the post-merge sync then holds.
		follow_paths: set[str] = set()
		if follow_active:
			try:
				divergent_at_head = load_divergent(Path(worktree))
			except (OSError, ValueError):
				divergent_at_head = None
			if divergent_at_head is not None:
				follow_paths = {path for path in pr_caused if live_path_class(path, divergent_at_head) == "follow"}
				if any(not _premerge_safe_path(path) for path in follow_paths):
					result["reason"] = "unsafe_path"
					return result
				pr_caused = pr_caused - follow_paths
				result["pending_sync"] = sorted(follow_paths)[:PREMERGE_MAX_PATHS]
		ordered = sorted(pr_caused)
		if any(not _premerge_safe_path(path) for path in ordered):
			result["reason"] = "unsafe_path"
			return result
		result["inherited"] = len(inherited)
		if not refusal and ordered:
			# Walk the drifted paths as `_classify_paths` does after the merge:
			# per path, the template commits since its live copy last changed
			# (base-side commits included); a path whose commits would push the
			# running set over the cap is held on its own and adds nothing to
			# the set, so an inherited path over the cap never holds this PR.
			walked = sorted(pr_caused | inherited | follow_paths)
			counts = _premerge_provenance_commits(git_dir, head, walked)
			if counts is None:
				result["reason"] = "commits_unavailable"
				return result
			seen: set[str] = set()
			budget_unknown = False
			shallow = False
			over_cap = False
			for path in walked:
				found = counts.get(path)
				own = path in pr_caused
				if found == "shallow" or (own and budget_unknown):
					if own:
						shallow = True
						break
					# An inherited path the history cannot count may or may not
					# use budget after the merge, so a later PR-caused path
					# cannot be vouched for.
					budget_unknown = True
					continue
				if not isinstance(found, set) or not found or len(seen | found) > cap:
					# Post-merge: no_template_commits or provenance_cap_exceeded.
					over_cap = over_cap or own
					continue
				seen |= found
			if shallow:
				# The fetched history ends before what must be counted, so the
				# count cannot be vouched for: hold (the caller fetches deeper
				# once on this reason).
				result.update(outcome="held", reason="provenance_history_shallow", paths=ordered[:PREMERGE_MAX_PATHS])
				if len(ordered) > PREMERGE_MAX_PATHS:
					result["omitted"] = len(ordered) - PREMERGE_MAX_PATHS
				return result
			if not over_cap:
				# Issue #11344: a review mirror commit holds even an
				# authorized branch (e.g. #10814's `claude/...` head).
				if mirrored:
					return _premerge_mirror_held(result, mirrored)
				result.update(outcome="exempt", reason="authorized_branch")
				return result
		if ordered:
			result.update(outcome="held", reason="template_ahead_of_live_copy", paths=ordered[:PREMERGE_MAX_PATHS])
			if len(ordered) > PREMERGE_MAX_PATHS:
				result["omitted"] = len(ordered) - PREMERGE_MAX_PATHS
		elif mirror_error:
			result["reason"] = mirror_error
			return result
		elif mirrored:
			# Issue #11344: no drift, but the review loop wrote these live
			# copies; a person releases the head (mirror-release).
			return _premerge_mirror_held(result, mirrored)
		else:
			result.update(outcome="clear", reason="follow_after_merge" if result.get("pending_sync") else "no_pr_caused_drift")
		return result
	finally:
		if added:
			try:
				_premerge_git(git_dir, "worktree", "remove", "--force", worktree)
			except (OSError, subprocess.TimeoutExpired):
				pass
		shutil.rmtree(scratch, ignore_errors=True)
		try:
			_premerge_git(git_dir, "worktree", "prune")
		except (OSError, subprocess.TimeoutExpired):
			pass


def _premerge_auto_write_bundle(review_dir: Path, inputs: dict) -> None:
	"""The review bundle in `load_bundle`'s layout plus state.json (paths and digest)."""
	if review_dir.is_symlink():
		raise ValueError("review dir is a symlink")
	if review_dir.exists():
		shutil.rmtree(review_dir)
	bundle = review_dir / "bundle"
	bundle.mkdir(parents=True)
	manifest = []
	for index, relative in enumerate(inputs["paths"]):
		item = inputs["results"][relative]
		diff_name = f"{index:03d}.diff"
		(bundle / diff_name).write_text(item.diff, encoding="utf-8")
		manifest.append({"path": relative, "diff": diff_name, "added": item.added, "removed": item.removed})
	(bundle / "manifest.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
	(review_dir / "state.json").write_text(json.dumps({"paths": inputs["paths"], "diff_sha256": inputs["diff_sha256"]}) + "\n", encoding="utf-8")


def _premerge_auto_review_verdict(review_dir: Path, inputs: dict) -> tuple[str, str, list[str]]:
	"""(verdict, reason, reasons) from the isolated review's files; anything unexpected holds."""
	helper = _auto_approve_module()
	if helper is None:
		raise ValueError("helper_unavailable")
	try:
		state = json.loads((review_dir / "state.json").read_text(encoding="utf-8"))
	except (OSError, ValueError):
		raise ValueError("state_unavailable") from None
	if not isinstance(state, dict) or state.get("paths") != inputs["paths"] or state.get("diff_sha256") != inputs["diff_sha256"]:
		raise ValueError("bundle_mismatch")
	try:
		engine_rc = json.loads((review_dir / "review_result.json").read_text(encoding="utf-8")).get("engine_rc")
	except (OSError, ValueError, AttributeError):
		return "hold", "review_error", []
	if engine_rc == 124:
		return "hold", "review_timeout", []
	if engine_rc != 0:
		return "hold", "review_error", []
	reply_path = review_dir / "reply.txt"
	text = None
	if reply_path.is_file() and not reply_path.is_symlink() and reply_path.stat().st_size <= REVIEW_REPLY_MAX_BYTES:
		text = reply_path.read_text(encoding="utf-8", errors="replace")
	verdict, reason, reasons = helper.parse_review_reply(text)
	if verdict == "approve":
		return "approve", "approved", reasons
	if verdict == "hold":
		return "hold", "rejected", reasons
	return "hold", reason if AUTO_CHECK_REASON_RE.match(reason or "") else "malformed", []


def _premerge_auto_cli(args: argparse.Namespace) -> int:
	"""premerge-auto-find|check|record (issue #12257). Prints one JSON line; exit 0, or 3 when nothing may be recorded."""
	def emit(payload: dict, code: int = 0) -> int:
		_auto_log(f"phase=premerge pr={args.pr} head={args.head} step={args.command} " + " ".join(f"{key}={value}" for key, value in sorted(payload.items()) if key != "detail"))
		print(json.dumps(payload, sort_keys=True))
		return code

	head = args.head.lower()
	if not MIRROR_RELEASE_SHA_RE.match(head) or not re.fullmatch(r"[1-9][0-9]{0,9}", args.pr) or not PREMERGE_REPO_RE.match(args.repository):
		return emit({"outcome": "error", "reason": "invalid_input"}, 3)
	pr = int(args.pr)
	secret = os.environ.get(AUTO_CHECK_SECRET_ENV) or ""
	if not secret:
		return emit({"outcome": "error", "reason": "signing_secret_unset"}, 3)
	if args.command == "premerge-auto-find":
		try:
			with open(args.comments_file, encoding="utf-8") as handle:
				comments = json.load(handle)
		except (OSError, ValueError):
			return emit({"outcome": "error", "reason": "comments_unavailable"}, 3)
		if not isinstance(comments, list):
			return emit({"outcome": "error", "reason": "comments_unavailable"}, 3)
		records = auto_check_records(comments, secret, args.repository, pr, head)
		return emit({"outcome": "found" if records else "none", "verdicts": sorted({record["verdict"] for record in records})})
	inputs = premerge_auto_inputs(args.git_dir, args.base.lower(), head, follow_exempt=follow_after_merge_active(args.repository))
	if not inputs["ok"]:
		return emit({"outcome": "error", "reason": inputs["reason"] or "inputs_failed"}, 3)
	review_dir = Path(args.review_dir)
	if args.command == "premerge-auto-check":
		if inputs["hold"]:
			path = next((relative for relative, item in inputs["results"].items() if item.rule), "")
			return emit({"outcome": "held", "reason": inputs["hold"], "path": path, "detail": _held_detail(inputs["results"])})
		try:
			_premerge_auto_write_bundle(review_dir, inputs)
		except (OSError, ValueError):
			return emit({"outcome": "error", "reason": "bundle_write_failed"}, 3)
		return emit({"outcome": "review_pending", "paths": len(inputs["paths"]), "diff_sha256": inputs["diff_sha256"]})
	review_reasons: list[str] = []
	if inputs["hold"]:
		verdict, reason = "hold", inputs["hold"]
	else:
		try:
			verdict, reason, review_reasons = _premerge_auto_review_verdict(review_dir, inputs)
		except (OSError, ValueError, UnicodeError) as exc:
			return emit({"outcome": "error", "reason": str(exc) if AUTO_CHECK_REASON_RE.match(str(exc)) else "review_files_unreadable"}, 3)
	try:
		body = auto_check_record_body(
			# A too_many_paths hold lists no paths, so its marker always fits
			# AUTO_CHECK_MARKER_RE (premerge-auto-find then sees it next run).
			secret, args.repository, pr, head, verdict, reason, [] if reason == "too_many_paths" else inputs["paths"],
			inputs["diff_sha256"], inputs["results"], review_reasons,
		)
		Path(args.body_file).write_text(body, encoding="utf-8")
	except (OSError, ValueError):
		return emit({"outcome": "error", "reason": "record_write_failed"}, 3)
	return emit({"outcome": "record", "verdict": verdict, "reason": reason})


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--root", default=str(REPO_ROOT))
	sub = parser.add_subparsers(dest="command", required=True)
	sub.add_parser("check")
	for name in ("plan", "sync"):
		command = sub.add_parser(name)
		command.add_argument("--before", required=True)
		command.add_argument("--after", required=True)
		if name == "sync":
			command.add_argument("--dry-run", action="store_true")
			command.add_argument("--keep-committed-security-paths", action="store_true")
			command.add_argument("--follow-class-only", action="store_true")
	sync_finish_parser = sub.add_parser("sync-finish")
	sync_finish_parser.add_argument("--review-dir", required=True)
	review_guard = sub.add_parser("review-guard")
	review_guard.add_argument("--reviewed-head", required=True)
	review_guard.add_argument("--base", required=True)
	review_guard.add_argument("--skip-follow-class", action="store_true")
	implementer_mirror = sub.add_parser("review-implementer-mirror")
	implementer_mirror.add_argument("--reviewed-head", required=True)
	implementer_mirror.add_argument("--base", required=True)
	implementer_mirror.add_argument("--base-tip", default="")
	implementer_mirror.add_argument("--skip-follow-class", action="store_true")
	follow = sub.add_parser("follow-normalize")
	follow.add_argument("--phase", required=True, choices=FOLLOW_PHASES)
	follow.add_argument("--base", required=True)
	follow.add_argument("--reviewed-head", default="")
	follow.add_argument("--head-ref", default="")
	follow.add_argument("--head-repo", default="")
	follow.add_argument("--repository", default="")
	follow.add_argument("--paths-out", default="")
	premerge = sub.add_parser("premerge-hold")
	premerge.add_argument("--git-dir", required=True)
	premerge.add_argument("--base", required=True)
	premerge.add_argument("--head", required=True)
	premerge.add_argument("--head-ref", required=True)
	premerge.add_argument("--head-repo", default="")
	premerge.add_argument("--repository", required=True)
	premerge.add_argument("--author-login", default="")
	premerge.add_argument("--author-type", default="")
	premerge.add_argument("--author-association", default="")
	premerge.add_argument("--title", default="")
	mirror_release_parser = sub.add_parser("mirror-release")
	mirror_release_parser.add_argument("--head", required=True)
	mirror_release_parser.add_argument("--reviews-file", required=True)
	mirror_release_parser.add_argument("--comments-file", required=True)
	# Issue #12257: all four turn on the auto_check release route.
	mirror_release_parser.add_argument("--git-dir", default="")
	mirror_release_parser.add_argument("--base", default="")
	mirror_release_parser.add_argument("--repository", default="")
	mirror_release_parser.add_argument("--pr", default="")
	auto_find = sub.add_parser("premerge-auto-find")
	auto_check = sub.add_parser("premerge-auto-check")
	auto_record = sub.add_parser("premerge-auto-record")
	for command in (auto_find, auto_check, auto_record):
		command.add_argument("--head", required=True)
		command.add_argument("--repository", required=True)
		command.add_argument("--pr", required=True)
	auto_find.add_argument("--comments-file", required=True)
	for command in (auto_check, auto_record):
		command.add_argument("--git-dir", required=True)
		command.add_argument("--base", required=True)
		command.add_argument("--review-dir", required=True)
	auto_record.add_argument("--body-file", required=True)
	args = parser.parse_args(argv)
	root = Path(args.root)
	if args.command in ("premerge-auto-find", "premerge-auto-check", "premerge-auto-record"):
		return _premerge_auto_cli(args)
	if args.command == "mirror-release":
		try:
			with open(args.reviews_file, encoding="utf-8") as handle:
				reviews = json.load(handle)
			with open(args.comments_file, encoding="utf-8") as handle:
				comments = json.load(handle)
			auto = None
			if args.git_dir and args.base and args.repository and args.pr:
				if not re.fullmatch(r"[1-9][0-9]{0,9}", args.pr):
					raise ValueError("invalid pr")
				auto = {"git_dir": args.git_dir, "base": args.base.lower(), "repository": args.repository, "pr": int(args.pr)}
			released = mirror_release(args.head.lower(), reviews, comments, auto=auto)
		except (OSError, ValueError) as exc:
			log(f"mirror_release error reason={type(exc).__name__}")
			return 2
		log(f"mirror_release released={str(released['released']).lower()} via={released['via']}")
		print(json.dumps(released, sort_keys=True))
		return 0
	if args.command == "premerge-hold":
		try:
			hold = premerge_hold(
				args.git_dir, args.base, args.head, args.head_ref, args.head_repo, args.repository,
				args.author_login, args.author_type, args.author_association, args.title,
			)
		except Exception as exc:  # noqa: BLE001 - any failure is an error outcome (fail closed)
			hold = {"outcome": "error", "reason": f"exception_{type(exc).__name__}", "paths": [], "inherited": 0}
		log(f"premerge_hold outcome={hold['outcome']} reason={hold['reason']} paths={len(hold['paths'])} inherited={hold['inherited']}")
		if hold.get("pending_sync"):
			_follow_log(f"phase=hold outcome={hold['outcome']} moved=0 restored=0 kept={len(hold['pending_sync'])} reason={hold['reason']}")
		print(json.dumps(hold, sort_keys=True))
		return 2 if hold["outcome"] == "error" else 0
	if args.command == "review-guard":
		try:
			withheld = review_twin_guard(root, args.reviewed_head, args.base, skip_follow=args.skip_follow_class)
		except (ReviewGuardError, OSError, ValueError) as exc:
			log(f"review_guard error reason={type(exc).__name__}")
			return 2
		for path in withheld:
			print(path)
		return 0
	if args.command == "review-implementer-mirror":
		try:
			mirror_paths = review_implementer_mirror_pairs(root, args.reviewed_head, args.base, args.base_tip, skip_follow=args.skip_follow_class)
		except (ReviewGuardError, OSError, ValueError) as exc:
			log(f"review_implementer_mirror error reason={type(exc).__name__}")
			return 2
		for path in mirror_paths:
			print(path)
		return 0
	if args.command == "follow-normalize":
		try:
			lines, summary = follow_normalize(
				root, args.phase, args.base.strip().lower(), args.reviewed_head.strip().lower(), args.head_ref, args.head_repo,
				args.repository, args.paths_out,
			)
		except (ReviewGuardError, OSError, ValueError, RuntimeError) as exc:
			reason = str(exc) if isinstance(exc, ReviewGuardError) and re.fullmatch(r"[A-Za-z]{1,64}", str(exc)) else type(exc).__name__
			_follow_log(f"phase={args.phase} outcome=error moved=0 restored=0 kept=0 reason={reason}")
			return 2
		_follow_log(
			f"phase={summary['phase']} outcome={summary['outcome']} moved={summary['moved']} restored={summary['restored']} "
			f"kept={summary['kept']} reason={summary['reason']}"
		)
		for line in lines:
			print(line)
		return 0
	if args.command == "sync-finish":
		return sync_finish(root, Path(args.review_dir))
	if args.command == "check":
		drift = mismatched(root)
		for relative in drift:
			print(f"{LIVE_PREFIX}{relative} differs from {TEMPLATE_PREFIX}{relative}")
		return 1 if drift else 0
	if args.command == "plan":
		for relative in plan(root, args.before, args.after):
			print(relative)
		return 0
	if args.keep_committed_security_paths and not args.dry_run:
		parser.error("--keep-committed-security-paths requires --dry-run")
	if args.follow_class_only and not args.dry_run:
		parser.error("--follow-class-only requires --dry-run")
	return sync(
		root, args.before, args.after, dry_run=args.dry_run, keep_committed_security_paths=args.keep_committed_security_paths,
		follow_class_only=args.follow_class_only,
	)


if __name__ == "__main__":
	raise SystemExit(main())
