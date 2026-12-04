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
  sync-finish --review-dir DIR: publish a sync that `sync` deferred for the
          AI security review (issue #10627; see below).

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

Log lines start with `CLAUDE_LIVE_SYNC` (auto-approval lines with
`CLAUDE_LIVE_SYNC_AUTO_APPROVE`).
"""

from __future__ import annotations

import argparse
import filecmp
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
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
			if PIPELINE_HEAD_RE.match(head["ref"]):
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
			if head_repo["full_name"].casefold() != repository.casefold():
				return False, "foreign_head_repo", str(number)
			user = pr.get("user")
			if not isinstance(user, dict) or not isinstance(user.get("login"), str):
				raise ValueError("invalid PR author")  # noqa: TRY004 - malformed API data holds the path
			if user.get("type") != "User" or user["login"].lower().endswith("[bot]"):
				return False, "bot_author", str(number)
			association = pr.get("author_association")
			if not isinstance(association, str) or association not in TRUSTED_AUTHOR_ASSOCIATIONS:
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
				if PIPELINE_MARKER_RE.match(pr_subject):
					return False, "pr_commit_marker", str(number)
				if SQUASHED_PR_RE.search(pr_subject):
					return False, "squashed_pr_commit", str(number)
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


def _commit_and_push(root: Path, branch: str, after: str, relatives: list[str], previous_sha: str, message: str) -> bool:
	try:
		_git(root, "checkout", "-B", branch, after)
		for relative in relatives:
			(root / LIVE_PREFIX / relative).parent.mkdir(parents=True, exist_ok=True)
			shutil.copy2(root / TEMPLATE_PREFIX / relative, root / LIVE_PREFIX / relative)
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
		log(f"error reason=git_stage_failed detail={_push_failure_detail(exc.stderr)}")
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


def _unsafe_sync_branch(root: Path, branch: str, base: str) -> bool:
	return (
		branch == base
		or branch.endswith(HELD_BRANCH_SUFFIX)
		or (branch != DEFAULT_SYNC_BRANCH and not branch.startswith(DEFAULT_SYNC_BRANCH + "-"))
		or _git(root, "check-ref-format", "--branch", branch, check=False).returncode != 0
	)


def sync(root: Path, before: str, after: str, *, dry_run: bool, keep_committed_security_paths: bool = False) -> int:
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
			(root / LIVE_PREFIX / relative).parent.mkdir(parents=True, exist_ok=True)
			shutil.copy2(root / TEMPLATE_PREFIX / relative, root / LIVE_PREFIX / relative)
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


def review_twin_guard(root: Path, reviewed_head: str, base: str) -> list[str]:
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
	sync_finish_parser = sub.add_parser("sync-finish")
	sync_finish_parser.add_argument("--review-dir", required=True)
	review_guard = sub.add_parser("review-guard")
	review_guard.add_argument("--reviewed-head", required=True)
	review_guard.add_argument("--base", required=True)
	args = parser.parse_args(argv)
	root = Path(args.root)
	if args.command == "review-guard":
		try:
			withheld = review_twin_guard(root, args.reviewed_head, args.base)
		except (ReviewGuardError, OSError, ValueError) as exc:
			log(f"review_guard error reason={type(exc).__name__}")
			return 2
		for path in withheld:
			print(path)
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
	return sync(root, args.before, args.after, dry_run=args.dry_run, keep_committed_security_paths=args.keep_committed_security_paths)


if __name__ == "__main__":
	raise SystemExit(main())
