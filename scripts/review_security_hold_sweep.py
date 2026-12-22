#!/usr/bin/env python3
"""Re-dispatch stale single-issue security holds for one final judge check.

Batching contract: each page accepts up to 50 open pull requests and returns
their head SHA plus the latest 100 issue comments. The sweep issues one REST
identity read, one GraphQL call per PR page, one paginated REST comment read
only for a PR with more than 100 comments and no current-head result or
stale-dispatch marker in that window, and one dispatch plus up to two marker POSTs per stale hold.
Missing, partial, or malformed data fails open by skipping the affected page
or PR; a later scheduled run retries it.

Transient holds (issue #11426): when the single-issue security gate could not
read a PR's comments (detail rate_limited or fresh_read_failed) it posts
`<!-- ai:security-pass-transient-hold:v1 head=<sha> detail=<detail> -->`.
The sweep reads that marker from the same GraphQL page, or from the full
comment history when the stale check already fetched it (no new reads), and
once it is SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES (default 30) old, names
the current head, and no newer trusted result marker exists, makes one
dispatch plus up to two marker POSTs per transient hold. The dispatch marker
`<!-- ai:security-followup-stale-dispatch:v1 head=<sha> transient_hold=<YYYYMMDDTHHMMSSZ> -->`
deduplicates per hold marker, and at most
TRANSIENT_HOLD_MAX_DISPATCHES_PER_HEAD dispatches run per head.

Token modes (SECURITY_HOLD_SWEEP_TOKEN_MODE, issue #7209):
- legacy (default): GH_TOKEN does everything and its account authors both the
  findings markers and the stale-dispatch markers.
- actions_token: GH_TOKEN is the job's github.token and does every listing,
  dispatch and marker POST. SECURITY_HOLD_FINDING_AUTHOR_TOKEN (the PAT, may be
  empty) is only used for one `gh api user` read that names the findings-marker
  author; it is removed from the environment before any other gh call. With no
  PAT the findings author is github-actions[bot], as in the review gate.
  Stale-dispatch markers are trusted from github-actions[bot] (author type Bot)
  and, for markers posted before this mode, from the PAT account.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any


RESULT_MARKER_RE = re.compile(
	r"^<!-- ai:single-issue-security-pass:v1 status=(pending|clean|findings|failed) "
	r"head=([0-9a-f]{40}) cycle=([1-9][0-9]*) -->$"
)
ACTIONS_TOKEN_LOGIN = "github-actions[bot]"
# GraphQL reports a Bot author's login without the "[bot]" suffix.
ACTIONS_TOKEN_GRAPHQL_LOGIN = "github-actions"
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?$")
TOKEN_MODES = ("legacy", "actions_token")
SWEEP_MARKER_RE = re.compile(
	r"^<!-- ai:security-followup-stale-dispatch:v1 head=([0-9a-f]{40}) cycle=([1-9][0-9]*) -->$"
)
# Issue #11426: transient-hold marker the gate posts, and the dispatch marker
# that deduplicates its retry. The dispatch form carries no cycle=, so
# SWEEP_MARKER_RE (fullmatch) never matches it.
TRANSIENT_HOLD_MARKER_RE = re.compile(
	r"^<!-- ai:security-pass-transient-hold:v1 head=([0-9a-f]{40}) detail=(rate_limited|fresh_read_failed) -->$"
)
TRANSIENT_DISPATCH_MARKER_RE = re.compile(
	r"^<!-- ai:security-followup-stale-dispatch:v1 head=([0-9a-f]{40}) transient_hold=([0-9]{8}T[0-9]{6}Z) -->$"
)
# A read failure that never clears (auth, say) must not dispatch a review on
# every tick forever (§26); three retries span more than one REST quota hour.
TRANSIENT_HOLD_MAX_DISPATCHES_PER_HEAD = 3
GRAPHQL_QUERY = """
query($owner:String!,$name:String!,$cursor:String){
  repository(owner:$owner,name:$name){
    defaultBranchRef{name}
    pullRequests(first:50,after:$cursor,states:OPEN,orderBy:{field:UPDATED_AT,direction:DESC}){
      nodes{
        number
        isDraft
        headRefOid
        comments(last:100){
          nodes{author{login __typename}body createdAt}
          pageInfo{hasPreviousPage}
        }
      }
      pageInfo{hasNextPage endCursor}
    }
  }
}
"""


def _log(message: str) -> None:
	print(f"SECURITY_HOLD_SWEEP {message}", flush=True)


def _last_nonempty_line(body: Any) -> str:
	if not isinstance(body, str):
		return ""
	lines = [line.strip() for line in body.splitlines() if line.strip()]
	return lines[-1] if lines else ""


def _parse_utc(value: Any) -> dt.datetime | None:
	if not isinstance(value, str):
		return None
	try:
		parsed_value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed_value if parsed_value.tzinfo is not None else None


def _author_matches(comment_payload: Any, logins: Any) -> bool:
	"""True when the comment author is one of logins.

	github-actions[bot] matches only an author of type Bot (GraphQL login
	"github-actions", REST login "github-actions[bot]"), so a user account
	named like the bot never matches.
	"""
	if not isinstance(comment_payload, dict):
		return False
	author = comment_payload.get("author") or {}
	if not isinstance(author, dict):
		return False
	login = author.get("login")
	if not isinstance(login, str) or not login:
		return False
	if login in (ACTIONS_TOKEN_LOGIN, ACTIONS_TOKEN_GRAPHQL_LOGIN):
		return ACTIONS_TOKEN_LOGIN in logins and author.get("__typename") == "Bot"
	return login in logins


def stale_candidate(pr_payload: Any, trusted_login: str, stale_hours: int, now: dt.datetime, sweep_marker_logins: Any = None) -> tuple[int, str, int] | None:
	if not isinstance(pr_payload, dict) or pr_payload.get("isDraft") is True:
		return None
	pr_number = pr_payload.get("number")
	head_sha = pr_payload.get("headRefOid")
	comments_payload = pr_payload.get("comments") or {}
	if not isinstance(pr_number, int) or pr_number < 1 or not isinstance(head_sha, str):
		return None
	if not isinstance(comments_payload, dict) or not isinstance(comments_payload.get("nodes"), list):
		return None
	comment_nodes = comments_payload["nodes"]
	finding_logins = {trusted_login}
	marker_logins = set(sweep_marker_logins) if sweep_marker_logins is not None else {trusted_login}

	latest_result: tuple[str, int, dt.datetime] | None = None
	dispatched_keys: set[tuple[str, int]] = set()
	for comment_payload in comment_nodes:
		if not isinstance(comment_payload, dict):
			continue
		last_line = _last_nonempty_line(comment_payload.get("body"))
		result_match = RESULT_MARKER_RE.fullmatch(last_line)
		if result_match:
			if result_match.group(2) != head_sha or not _author_matches(comment_payload, finding_logins):
				continue
			created_at = _parse_utc(comment_payload.get("createdAt"))
			if created_at is not None and (latest_result is None or created_at >= latest_result[2]):
				latest_result = (result_match.group(1), int(result_match.group(3)), created_at)
			continue
		dispatch_match = SWEEP_MARKER_RE.fullmatch(last_line)
		if dispatch_match and _author_matches(comment_payload, marker_logins):
			dispatched_keys.add((dispatch_match.group(1), int(dispatch_match.group(2))))

	if latest_result is None or latest_result[0] != "findings":
		return None
	_, cycle, created_at = latest_result
	if now - created_at < dt.timedelta(hours=stale_hours) or (head_sha, cycle) in dispatched_keys:
		return None
	return pr_number, head_sha, cycle


def transient_hold_candidate(pr_payload: Any, trusted_login: str, retry_minutes: int, now: dt.datetime, sweep_marker_logins: Any = None) -> tuple[int, str, str, str] | None:
	"""(pr, head, detail, hold_key) for a transient hold to retry, else None.

	The newest trusted transient-hold marker must name the current head, be at
	least retry_minutes old, and have no newer trusted current-head result
	marker. hold_key (the marker's createdAt as YYYYMMDDTHHMMSSZ) must not have
	a trusted dispatch marker yet, and the head stays under the dispatch cap.
	"""
	if not isinstance(pr_payload, dict) or pr_payload.get("isDraft") is True:
		return None
	pr_number = pr_payload.get("number")
	head_sha = pr_payload.get("headRefOid")
	comments_payload = pr_payload.get("comments") or {}
	if not isinstance(pr_number, int) or pr_number < 1 or not isinstance(head_sha, str):
		return None
	if not isinstance(comments_payload, dict) or not isinstance(comments_payload.get("nodes"), list):
		return None
	finding_logins = {trusted_login}
	marker_logins = set(sweep_marker_logins) if sweep_marker_logins is not None else {trusted_login}

	latest_hold: tuple[str, dt.datetime] | None = None
	latest_result_at: dt.datetime | None = None
	dispatched_holds: set[str] = set()
	for comment_payload in comments_payload["nodes"]:
		if not isinstance(comment_payload, dict):
			continue
		last_line = _last_nonempty_line(comment_payload.get("body"))
		result_match = RESULT_MARKER_RE.fullmatch(last_line)
		if result_match:
			if result_match.group(2) == head_sha and _author_matches(comment_payload, finding_logins):
				created_at = _parse_utc(comment_payload.get("createdAt"))
				if created_at is not None and (latest_result_at is None or created_at > latest_result_at):
					latest_result_at = created_at
			continue
		hold_match = TRANSIENT_HOLD_MARKER_RE.fullmatch(last_line)
		if hold_match:
			if hold_match.group(1) == head_sha and _author_matches(comment_payload, finding_logins):
				created_at = _parse_utc(comment_payload.get("createdAt"))
				if created_at is not None and (latest_hold is None or created_at >= latest_hold[1]):
					latest_hold = (hold_match.group(2), created_at)
			continue
		dispatch_match = TRANSIENT_DISPATCH_MARKER_RE.fullmatch(last_line)
		if dispatch_match and dispatch_match.group(1) == head_sha and _author_matches(comment_payload, marker_logins):
			dispatched_holds.add(dispatch_match.group(2))

	if latest_hold is None:
		return None
	detail, hold_at = latest_hold
	if latest_result_at is not None and latest_result_at >= hold_at:
		return None
	if now - hold_at < dt.timedelta(minutes=retry_minutes):
		return None
	hold_key = hold_at.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
	if hold_key in dispatched_holds:
		return None
	if len(dispatched_holds) >= TRANSIENT_HOLD_MAX_DISPATCHES_PER_HEAD:
		_log(f"pr={pr_number} head={head_sha} kind=transient_hold outcome=skip reason=retry_cap")
		# The judge's last alert was a WARNING promising a re-run; retries have
		# stopped, so make the give-up visible to a person.
		print(f"::error::Security pass on PR #{pr_number} is still held (transient hold, {detail}) after {TRANSIENT_HOLD_MAX_DISPATCHES_PER_HEAD} review re-runs on head {head_sha}; the sweep stopped retrying. Needs a human: check the security-pass comments, then re-run the audit or decide the merge.", flush=True)
		return None
	return pr_number, head_sha, detail, hold_key


def _transient_retry_minutes() -> int:
	try:
		retry_minutes = int(os.environ.get("SECURITY_PASS_TRANSIENT_HOLD_RETRY_MINUTES", "30"))
	except ValueError:
		return 30
	return retry_minutes if retry_minutes > 0 else 30


def _post_dispatch_marker(repository: str, pr_number: int, marker_body: str) -> bool:
	"""One marker POST plus one retry after 2s; True when it was posted."""
	comment_result = _run_gh(["api", f"repos/{repository}/issues/{pr_number}/comments", "-f", f"body={marker_body}"])
	if comment_result.returncode != 0:
		# One retry: a lost marker costs a duplicate judge run on the next tick.
		time.sleep(2)
		comment_result = _run_gh(["api", f"repos/{repository}/issues/{pr_number}/comments", "-f", f"body={marker_body}"])
	return comment_result.returncode == 0


def _has_current_head_result(pr_payload: Any, trusted_login: str, sweep_marker_logins: Any = None) -> bool:
	"""True when the fetched comment window holds a trusted current-head result
	or stale-dispatch marker. Either one is newer than anything beyond the
	window, so the full comment history cannot change the decision."""
	if not isinstance(pr_payload, dict):
		return False
	head_sha = pr_payload.get("headRefOid")
	comment_nodes = (pr_payload.get("comments") or {}).get("nodes") if isinstance(pr_payload.get("comments"), dict) else None
	if not isinstance(comment_nodes, list):
		return False
	finding_logins = {trusted_login}
	marker_logins = set(sweep_marker_logins) if sweep_marker_logins is not None else {trusted_login}
	for comment_payload in comment_nodes:
		if not isinstance(comment_payload, dict):
			continue
		last_line = _last_nonempty_line(comment_payload.get("body"))
		result_match = RESULT_MARKER_RE.fullmatch(last_line)
		if result_match:
			if result_match.group(2) == head_sha and _author_matches(comment_payload, finding_logins):
				return True
			continue
		# A recent dispatch marker means this head was already rechecked;
		# skip the paginated history read on every later tick.
		dispatch_match = SWEEP_MARKER_RE.fullmatch(last_line)
		if dispatch_match and dispatch_match.group(1) == head_sha and _author_matches(comment_payload, marker_logins):
			return True
	return False


def _full_comment_nodes(repository: str, pr_number: int) -> list[dict] | None:
	"""Every issue comment on the PR in the GraphQL node shape, or None on failure."""
	pages = _gh_json(["api", "--paginate", "--slurp", f"repos/{repository}/issues/{pr_number}/comments?per_page=100"])
	if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
		return None
	return [
		{"author": {"login": (comment.get("user") or {}).get("login"), "__typename": (comment.get("user") or {}).get("type")}, "body": comment.get("body"), "createdAt": comment.get("created_at")}
		for page in pages for comment in page if isinstance(comment, dict)
	]


_SIGNED_COMMENTS_CHECKED = False


def _activate_signed_comments() -> None:
	"""Put the signed job-token comment shim on PATH, once (run-volume plan item 15).

	With AI_COMMENT_SIGNING_SECRET set, runs `AI_COMMENT_SIG_ACTIVATE_ONLY=1
	source gh_helpers.sh` from this script's directory, so the `gh` comment
	calls of this process are signed even when no earlier step of the job
	loaded the shim. No API call. Fail-open: any error leaves PATH unchanged.
	"""
	global _SIGNED_COMMENTS_CHECKED
	if _SIGNED_COMMENTS_CHECKED:
		return
	_SIGNED_COMMENTS_CHECKED = True
	helpers = Path(__file__).resolve().with_name("gh_helpers.sh")
	if not os.environ.get("AI_COMMENT_SIGNING_SECRET") or not helpers.is_file():
		return
	try:
		shim_dir = subprocess.run(
			["bash", "-c", 'AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$1" >/dev/null 2>&1; printf "%s" "${AI_COMMENT_SIG_SHIM_DIR:-}"', "_", str(helpers)],
			capture_output=True, text=True, check=False, timeout=60,
		).stdout.strip()
	except (OSError, subprocess.SubprocessError):
		return
	path_entries = os.environ.get("PATH", "").split(os.pathsep)
	if shim_dir and os.path.isdir(shim_dir) and shim_dir not in path_entries:
		os.environ["PATH"] = os.pathsep.join([shim_dir, *path_entries])


def _run_gh(arguments: list[str]) -> subprocess.CompletedProcess[str]:
	_activate_signed_comments()
	return subprocess.run(["gh", *arguments], capture_output=True, text=True, check=False)


def _gh_json(arguments: list[str]) -> Any | None:
	result = _run_gh(arguments)
	if result.returncode != 0:
		return None
	try:
		return json.loads(result.stdout)
	except json.JSONDecodeError:
		return None


def _gh_identity(token: str) -> str:
	"""Login of token's account via one `gh api user` call, or "" on failure.

	The token reaches only this subprocess.
	"""
	if not token:
		return ""
	try:
		result = subprocess.run(
			["gh", "api", "user", "--jq", ".login // \"\""],
			capture_output=True, text=True, check=False, timeout=60,
			env={**os.environ, "GH_TOKEN": token},
		)
	except (OSError, subprocess.TimeoutExpired):
		return ""
	login = result.stdout.strip() if result.returncode == 0 else ""
	return login if LOGIN_RE.fullmatch(login) else ""


def _resolve_authors() -> tuple[str, frozenset[str]] | None:
	"""(findings-marker author, stale-dispatch-marker authors), or None to skip."""
	token_mode = os.environ.get("SECURITY_HOLD_SWEEP_TOKEN_MODE", "") or "legacy"
	if token_mode not in TOKEN_MODES:
		_log("outcome=skip reason=invalid_token_mode")
		return None
	if token_mode == "legacy":
		identity_result = _run_gh(["api", "user", "--jq", ".login // \"\""])
		trusted_login = identity_result.stdout.strip() if identity_result.returncode == 0 else ""
		if not trusted_login:
			_log("outcome=skip reason=identity_unavailable")
			return None
		return trusted_login, frozenset({trusted_login})
	# actions_token: the PAT names the findings author and nothing else.
	finding_author_token = os.environ.pop("SECURITY_HOLD_FINDING_AUTHOR_TOKEN", "")
	if not finding_author_token:
		return ACTIONS_TOKEN_LOGIN, frozenset({ACTIONS_TOKEN_LOGIN})
	finding_login = _gh_identity(finding_author_token)
	del finding_author_token
	if not finding_login:
		_log("outcome=skip reason=finding_identity_unavailable")
		return None
	# Markers the PAT posted before this mode still deduplicate; extra dedup
	# authors can only suppress a recheck, never cause one.
	return finding_login, frozenset({ACTIONS_TOKEN_LOGIN, finding_login})


def main() -> int:
	if os.environ.get("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
		_log("outcome=skip reason=disabled")
		return 0
	repository = os.environ.get("REPOSITORY", "")
	if repository.count("/") != 1:
		_log("outcome=skip reason=invalid_repository")
		return 0
	try:
		stale_hours = int(os.environ.get("SECURITY_PASS_FOLLOWUP_STALE_HOURS", "24"))
	except ValueError:
		stale_hours = 24
	if stale_hours <= 0:
		stale_hours = 24

	authors = _resolve_authors()
	if authors is None:
		return 0
	trusted_login, sweep_marker_logins = authors
	owner, repo_name = repository.split("/", 1)
	workflow_name = os.environ.get("SECURITY_HOLD_REVIEW_WORKFLOW", "") or (
		"internal-review.yml" if repository == "shubhodeep1/coding-workflows" else "ai-review.yml"
	)
	transient_retry_minutes = _transient_retry_minutes()
	now = dt.datetime.now(dt.timezone.utc)
	cursor = ""
	dispatched = 0

	while True:
		graphql_args = ["api", "graphql", "-f", f"query={GRAPHQL_QUERY}", "-f", f"owner={owner}", "-f", f"name={repo_name}"]
		if cursor:
			graphql_args.extend(["-f", f"cursor={cursor}"])
		response_payload = _gh_json(graphql_args)
		if not isinstance(response_payload, dict) or response_payload.get("errors"):
			_log("outcome=skip reason=pr_listing_unavailable")
			return 0
		data_payload = response_payload.get("data") or {}
		repository_payload = data_payload.get("repository") if isinstance(data_payload, dict) else None
		if not isinstance(repository_payload, dict):
			_log("outcome=skip reason=pr_listing_unavailable")
			return 0
		default_branch = ((repository_payload.get("defaultBranchRef") or {}).get("name"))
		pull_requests = repository_payload.get("pullRequests") or {}
		if not isinstance(default_branch, str) or not default_branch or not isinstance(pull_requests, dict):
			_log("outcome=skip reason=pr_listing_malformed")
			return 0
		for pr_payload in pull_requests.get("nodes") or []:
			candidate = stale_candidate(pr_payload, trusted_login, stale_hours, now, sweep_marker_logins)
			# Issue #11426: the transient-hold check sees the full history whenever
			# it was fetched below, so a hold marker or earlier transient dispatch
			# marker beyond the newest 100 comments still counts (no extra read).
			transient_payload = pr_payload
			comments_page = (pr_payload.get("comments") or {}).get("pageInfo") if isinstance(pr_payload, dict) and isinstance(pr_payload.get("comments"), dict) else None
			if (candidate is None and isinstance(pr_payload, dict) and isinstance(pr_payload.get("number"), int)
				and isinstance(comments_page, dict) and comments_page.get("hasPreviousPage") is True
				and not _has_current_head_result(pr_payload, trusted_login, sweep_marker_logins)):
				# The findings marker may sit beyond the latest 100 comments.
				full_nodes = _full_comment_nodes(repository, pr_payload["number"])
				if full_nodes is None:
					_log(f"pr={pr_payload['number']} outcome=skip reason=comment_history_unavailable")
					continue
				transient_payload = {**pr_payload, "comments": {"nodes": full_nodes}}
				candidate = stale_candidate(transient_payload, trusted_login, stale_hours, now, sweep_marker_logins)
			if candidate is None:
				# Issue #11426: same page or already-fetched history nodes, no new read.
				transient = transient_hold_candidate(transient_payload, trusted_login, transient_retry_minutes, now, sweep_marker_logins)
				if transient is None:
					continue
				pr_number, head_sha, detail, hold_key = transient
				dispatch_result = _run_gh([
					"workflow", "run", workflow_name, "--repo", repository, "--ref", default_branch,
					"-f", f"pr_number={pr_number}", "-f", "allow_workflow_edits=false", "-f", "force_rb_judge=true",
				])
				if dispatch_result.returncode != 0:
					_log(f"pr={pr_number} head={head_sha} kind=transient_hold detail={detail} outcome=dispatch_failed")
					print(f"::warning::Could not dispatch {workflow_name} for transient security hold on PR #{pr_number}; the next scheduled sweep retries.", flush=True)
					continue
				marker_body = (
					"Scheduled a review re-run because the single-issue security pass could not read this PR's comments "
					f"({detail}).\n\n<!-- ai:security-followup-stale-dispatch:v1 head={head_sha} transient_hold={hold_key} -->"
				)
				marker_state = "posted" if _post_dispatch_marker(repository, pr_number, marker_body) else "failed"
				_log(f"pr={pr_number} head={head_sha} kind=transient_hold detail={detail} outcome=dispatched marker={marker_state}")
				if marker_state == "failed":
					# Without the marker neither the per-hold dedupe nor the per-head cap
					# sees this dispatch, so the next tick dispatches again (§26).
					print(f"::warning::Could not record the transient-hold dispatch marker on PR #{pr_number}; the next scheduled sweep may dispatch the review again.", flush=True)
				dispatched += 1
				continue
			pr_number, head_sha, cycle = candidate
			dispatch_result = _run_gh([
				"workflow", "run", workflow_name, "--repo", repository, "--ref", default_branch,
				"-f", f"pr_number={pr_number}", "-f", "allow_workflow_edits=false", "-f", "force_rb_judge=true",
			])
			if dispatch_result.returncode != 0:
				_log(f"pr={pr_number} head={head_sha} cycle={cycle} outcome=dispatch_failed")
				print(f"::warning::Could not dispatch {workflow_name} for stale security hold on PR #{pr_number}; the next scheduled sweep retries.", flush=True)
				continue
			marker_body = (
				"Scheduled a review-blocked judge recheck because this head's security follow-ups exceeded "
				f"{stale_hours} hour(s).\n\n<!-- ai:security-followup-stale-dispatch:v1 head={head_sha} cycle={cycle} -->"
			)
			comment_result = _run_gh(["api", f"repos/{repository}/issues/{pr_number}/comments", "-f", f"body={marker_body}"])
			if comment_result.returncode != 0:
				# One retry: a lost marker costs a duplicate judge run on the next tick.
				time.sleep(2)
				comment_result = _run_gh(["api", f"repos/{repository}/issues/{pr_number}/comments", "-f", f"body={marker_body}"])
			if comment_result.returncode != 0:
				_log(f"pr={pr_number} head={head_sha} cycle={cycle} outcome=dispatched marker=failed")
			else:
				_log(f"pr={pr_number} head={head_sha} cycle={cycle} outcome=dispatched marker=posted")
			dispatched += 1
		page_info = pull_requests.get("pageInfo") or {}
		if page_info.get("hasNextPage") is not True:
			break
		cursor = page_info.get("endCursor")
		if not isinstance(cursor, str) or not cursor:
			_log("outcome=skip reason=pagination_incomplete")
			return 0

	_log(f"outcome=complete dispatched={dispatched}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
