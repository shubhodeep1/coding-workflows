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

Must-fix holds (issue #12533): when the review refuses a merge because a
must-fix follow-up routed to the PR's head branch is open, it posts
`<!-- ai:must-fix-hold:v1 head=<sha> issue=<n> -->` (issue=0: the follow-up
state could not be read). From the same GraphQL pages (no new comment read)
the sweep collects trusted current-head hold markers, then reads the state of
every candidate issue in one aliased GraphQL call per 100 issues (only on a
tick with candidates). A closed (or deleted) issue, or issue=0 once 30
minutes old, gets one dispatch plus up to two marker POSTs, recorded as
`<!-- ai:must-fix-hold-dispatch:v1 head=<sha> issue=<n> attempt=<k> -->`
(one per head and issue; issue=0 up to 3 times, 30 minutes apart; at most
MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD per head). A failed state read skips the
issue candidates for the tick (fail open; the next tick retries). This part
runs with SINGLE_ISSUE_SECURITY_PASS_ENABLED off (the stale and transient
parts then do not run); REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false turns it off.

Security-hold releases (issue #12765): the review records an unreachable
security finding as `<!-- ai:security-hold:v1 pr=<pr> entry=<id> path=<hash>
followup=<n> tracker=<n> -->` lines and releases a head with
`<!-- ai:security-hold-release:v1 pr=<pr> entry=<id> head=<sha> run=<id> -->`
(trusted logins, lines outside code fences). From the same GraphQL pages (no
new comment read) the sweep collects, per follow-up / tracker key, records
with no release for the current head and no
`<!-- ai:security-hold-dispatch:v1 head=<sha> followup=<n> tracker=<n> attempt=<k> -->`
for that head and key. The follow-up states ride on the must-fix state read:
one aliased GraphQL call per 100 issues for the union of both parts, with
stateReason requested only on a tick with security candidates. A tracker key
(live-copy finding, #11917) costs one paginated comment read of the tracker
issue per tick, only while such a candidate exists. Only a follow-up closed as
COMPLETED, or a done operator-step entry `review-live-copy-<pr>`, gets one
dispatch of a normal review run (no force_rb_judge: that input skips the
reviewers and the editor, and only a review that runs them can write the
release; the review gate re-arms its terminal and clean same-head skips for
one review on a trusted dispatch marker for the head, reason
security_hold_resume in scripts/review_autofix_step_evaluate_gate.sh) plus up
to two marker POSTs; at most
SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD dispatches run per head, then an
::error:: asks for a human. A failed state or tracker read skips those
candidates for the tick (fail open: the PR stays held and the next tick
retries). A record line posted after a release revokes that release (the
review re-posts the record when it raises the finding again). When the newest
100 comments do not reach the start of the PR, the sweep reads the full comment
history once for that PR when the stale security-pass check would read it
anyway (no current-head result in the window) or the window shows a trusted
security-hold line, at most SECURITY_HOLD_HISTORY_MAX_READS PRs per tick; a
record beyond the window of a PR with neither signal is not seen (the PR stays
held, fail closed). Runs under
REVIEW_UNREACHABLE_FOLLOWUP_ENABLED like the must-fix part.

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
# Issue #12533: the must-fix hold marker the review posts when it refuses a
# merge because a routed follow-up issue is open (issue=0: the state could not
# be read), and the dispatch marker that deduplicates its resume per head and
# issue. Neither full-matches SWEEP_MARKER_RE or TRANSIENT_DISPATCH_MARKER_RE.
MUST_FIX_HOLD_MARKER_RE = re.compile(
	r"^<!-- ai:must-fix-hold:v1 head=([0-9a-f]{40}) issue=(0|[1-9][0-9]{0,9}) -->$"
)
MUST_FIX_DISPATCH_MARKER_RE = re.compile(
	r"^<!-- ai:must-fix-hold-dispatch:v1 head=([0-9a-f]{40}) issue=(0|[1-9][0-9]{0,9}) attempt=([1-9]) -->$"
)
MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD = 3
# Issue #12765: durable security-hold record / release lines (anywhere in a
# trusted comment, outside code fences) and the sweep's dispatch marker (the
# last non-empty line). The PR number is checked against the payload.
SECURITY_HOLD_RECORD_RE = re.compile(
	r"^<!-- ai:security-hold:v1 pr=([1-9][0-9]{0,9}) entry=(iss_[0-9a-f]{16}(?::[0-9]{1,4})?) path=([0-9a-f]{16}) followup=(0|[1-9][0-9]{0,9}) tracker=(0|[1-9][0-9]{0,9}) -->$"
)
SECURITY_HOLD_RELEASE_RE = re.compile(
	r"^<!-- ai:security-hold-release:v1 pr=([1-9][0-9]{0,9}) entry=(iss_[0-9a-f]{16}(?::[0-9]{1,4})?) head=([0-9a-f]{40}) run=([0-9]{1,20}) -->$"
)
SECURITY_HOLD_DISPATCH_RE = re.compile(
	r"^<!-- ai:security-hold-dispatch:v1 head=([0-9a-f]{40}) followup=(0|[1-9][0-9]{0,9}) tracker=(0|[1-9][0-9]{0,9}) attempt=([1-9]) -->$"
)
SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD = 3
# Issue #12765: full comment-history reads per tick for PRs whose newest 100
# comments do not reach the start (a hold record is posted once and can fall
# out of that window on a busy PR).
SECURITY_HOLD_HISTORY_MAX_READS = 10
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
MUST_FIX_UNREADABLE_RETRY_MINUTES = 30
ISSUE_STATE_ALIAS_CHUNK = 100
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


def must_fix_hold_candidates(pr_payload: Any, marker_logins: Any, now: dt.datetime) -> list[tuple[int, str, int, int]]:
	"""[(pr, head, issue, attempt)] for must-fix holds on the current head to resume.

	Issue #12533. A hold marker counts only as the last non-empty line of a
	comment by a trusted login (the bot only with author type Bot). An issue
	above 0 is resumed once (no dispatch marker for head and issue yet) and
	only after main() finds the issue no longer open. issue=0 (unreadable)
	is retried once the hold and the newest issue=0 dispatch are at least
	MUST_FIX_UNREADABLE_RETRY_MINUTES old, and is dropped when a newer hold
	for a real issue exists. At most MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD
	dispatches run per head.
	"""
	if not isinstance(pr_payload, dict) or pr_payload.get("isDraft") is True:
		return []
	pr_number = pr_payload.get("number")
	head_sha = pr_payload.get("headRefOid")
	comments_payload = pr_payload.get("comments") or {}
	if not isinstance(pr_number, int) or pr_number < 1 or not isinstance(head_sha, str):
		return []
	if not isinstance(comments_payload, dict) or not isinstance(comments_payload.get("nodes"), list):
		return []
	logins = set(marker_logins or ())
	holds: dict[int, dt.datetime] = {}
	dispatches: dict[int, list[dt.datetime]] = {}
	for comment_payload in comments_payload["nodes"]:
		if not isinstance(comment_payload, dict) or not _author_matches(comment_payload, logins):
			continue
		last_line = _last_nonempty_line(comment_payload.get("body"))
		created_at = _parse_utc(comment_payload.get("createdAt"))
		if created_at is None:
			continue
		hold_match = MUST_FIX_HOLD_MARKER_RE.fullmatch(last_line)
		if hold_match:
			if hold_match.group(1) == head_sha:
				issue_number = int(hold_match.group(2))
				if issue_number not in holds or created_at > holds[issue_number]:
					holds[issue_number] = created_at
			continue
		dispatch_match = MUST_FIX_DISPATCH_MARKER_RE.fullmatch(last_line)
		if dispatch_match and dispatch_match.group(1) == head_sha:
			dispatches.setdefault(int(dispatch_match.group(2)), []).append(created_at)
	if not holds:
		return []
	total_dispatches = sum(len(items) for items in dispatches.values())
	retry_window = dt.timedelta(minutes=MUST_FIX_UNREADABLE_RETRY_MINUTES)
	pending: list[tuple[int, str, int, int]] = []
	unreadable_capped = False
	for issue_number in sorted(holds):
		hold_at = holds[issue_number]
		issue_dispatches = dispatches.get(issue_number, [])
		if issue_number > 0:
			if issue_dispatches:
				continue
		else:
			if any(number > 0 and created > hold_at for number, created in holds.items()):
				continue
			if now - hold_at < retry_window:
				continue
			if len(issue_dispatches) >= MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD:
				unreadable_capped = True
				continue
			if issue_dispatches and now - max(issue_dispatches) < retry_window:
				continue
		pending.append((pr_number, head_sha, issue_number, len(issue_dispatches) + 1))
	if not pending and not unreadable_capped:
		return []
	# An issue=0 hold that used its retries reports the cap too, so the PR is
	# not left held without the documented operator signal.
	if unreadable_capped or total_dispatches >= MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD:
		_log(f"pr={pr_number} head={head_sha} kind=must_fix_hold outcome=skip reason=retry_cap")
		print(f"::error::PR #{pr_number} is still held by a must-fix follow-up (head {head_sha}) after {MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD} review re-runs; the sweep stopped retrying. Needs a human: check the follow-up issue and the PR's merge-hold comments.", flush=True)
		return []
	return pending[: MUST_FIX_HOLD_MAX_DISPATCHES_PER_HEAD - total_dispatches]


def _outside_fence_lines(text: Any) -> list[str]:
	"""Stripped lines of text that sit outside code fences."""
	if not isinstance(text, str):
		return []
	lines: list[str] = []
	fence: str | None = None
	for raw in text.splitlines():
		match = _FENCE_RE.match(raw)
		if fence is None:
			if match:
				fence = match.group(1)
				continue
			lines.append(raw.strip())
		elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
			fence = None
	return lines


def security_hold_release_candidates(pr_payload: Any, marker_logins: Any, now: dt.datetime) -> list[tuple[int, str, int, int, int]]:
	"""[(pr, head, followup, tracker, attempt)] security-hold keys to resume.

	Issue #12765. Records and releases count on any line outside code fences
	of a comment by a trusted login (the bot only with author type Bot); the
	newest record per entry wins. A key (followup, tracker) is a candidate when
	one of its entries has no release for the current head and no dispatch
	marker names that head and key. 0/0 (follow-up not filed yet) is never a
	candidate. main() dispatches only once the follow-up is closed as
	completed or the tracker entry is done. At most
	SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD dispatches run per head.
	`now` is unused today; it keeps the call shape of must_fix_hold_candidates.
	"""
	del now
	if not isinstance(pr_payload, dict) or pr_payload.get("isDraft") is True:
		return []
	pr_number = pr_payload.get("number")
	head_sha = pr_payload.get("headRefOid")
	comments_payload = pr_payload.get("comments") or {}
	if not isinstance(pr_number, int) or pr_number < 1 or not isinstance(head_sha, str):
		return []
	if not isinstance(comments_payload, dict) or not isinstance(comments_payload.get("nodes"), list):
		return []
	logins = set(marker_logins or ())
	records: dict[str, tuple[int, int]] = {}
	released: set[str] = set()
	dispatches: dict[tuple[int, int], int] = {}
	# A record revokes only earlier releases, so read the comments oldest first.
	ordered_nodes = sorted((node for node in comments_payload["nodes"] if isinstance(node, dict)), key=lambda node: str(node.get("createdAt") or node.get("created_at") or ""))
	for comment_payload in ordered_nodes:
		if not _author_matches(comment_payload, logins):
			continue
		body = comment_payload.get("body")
		for line in _outside_fence_lines(body):
			record_match = SECURITY_HOLD_RECORD_RE.fullmatch(line)
			if record_match and int(record_match.group(1)) == pr_number:
				records[record_match.group(2)] = (int(record_match.group(4)), int(record_match.group(5)))
				# A record posted after a release (finding raised again) revokes it.
				released.discard(record_match.group(2))
				continue
			release_match = SECURITY_HOLD_RELEASE_RE.fullmatch(line)
			if release_match and int(release_match.group(1)) == pr_number and release_match.group(3) == head_sha:
				released.add(release_match.group(2))
		dispatch_match = SECURITY_HOLD_DISPATCH_RE.fullmatch(_last_nonempty_line(body))
		if dispatch_match and dispatch_match.group(1) == head_sha:
			key = (int(dispatch_match.group(2)), int(dispatch_match.group(3)))
			dispatches[key] = dispatches.get(key, 0) + 1
	keys = sorted({value for entry, value in records.items() if entry not in released and value != (0, 0)})
	pending = [key for key in keys if key not in dispatches]
	if not pending:
		return []
	total_dispatches = sum(dispatches.values())
	if total_dispatches >= SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD:
		_log(f"pr={pr_number} head={head_sha} kind=security_hold outcome=skip reason=retry_cap")
		print(f"::error::PR #{pr_number} is still held by an unreachable security finding (head {head_sha}) after {SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD} review re-runs; the sweep stopped retrying. Needs a human: check the follow-up issue and the PR's security-hold comments.", flush=True)
		return []
	return [
		(pr_number, head_sha, followup, tracker, total_dispatches + index + 1)
		for index, (followup, tracker) in enumerate(pending[: SECURITY_HOLD_RELEASE_MAX_DISPATCHES_PER_HEAD - total_dispatches])
	]


def _normalize_signed_nodes(pr_payload: Any) -> Any:
	"""Strip valid comment signatures locally (no API call), or return pr_payload.

	With AI_COMMENT_SIGNING_SECRET set, comments posted through the signed
	job-token shim end in a signature line; comment_signature.normalize_comment
	restores the body and the signer. Any failure keeps the raw nodes, which
	fails toward no dispatch.
	"""
	secret = os.environ.get("AI_COMMENT_SIGNING_SECRET", "")
	if not secret or not isinstance(pr_payload, dict) or not isinstance(pr_payload.get("comments"), dict):
		return pr_payload
	nodes = pr_payload["comments"].get("nodes")
	if not isinstance(nodes, list):
		return pr_payload
	try:
		import importlib.util
		module_path = Path(__file__).resolve().with_name("comment_signature.py")
		spec = importlib.util.spec_from_file_location("_sweep_comment_signature", module_path)
		if spec is None or spec.loader is None:
			return pr_payload
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		normalized = [module.normalize_comment(node, secret) for node in nodes]
	except Exception:  # noqa: BLE001 - fail toward the raw nodes
		return pr_payload
	return {**pr_payload, "comments": {**pr_payload["comments"], "nodes": normalized}}


def _issue_states(owner: str, repo_name: str, issue_numbers: list[int], with_reason: bool = False) -> dict[int, Any] | None:
	"""{issue: OPEN|CLOSED|NOT_FOUND} via aliased GraphQL (one call per 100), or None on failure.

	with_reason=True (issue #12765) also requests stateReason, and the values
	become (state, stateReason or None).
	"""
	states: dict[int, Any] = {}
	fields = "state stateReason" if with_reason else "state"
	unique_numbers = sorted({number for number in issue_numbers if isinstance(number, int) and number > 0})
	for start in range(0, len(unique_numbers), ISSUE_STATE_ALIAS_CHUNK):
		chunk = unique_numbers[start:start + ISSUE_STATE_ALIAS_CHUNK]
		aliases = " ".join(f"i{number}: issue(number:{int(number)}){{{fields}}}" for number in chunk)
		query = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){" + aliases + "}}"
		result = _run_gh(["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={repo_name}"])
		try:
			payload = json.loads(result.stdout) if result.stdout.strip() else None
		except json.JSONDecodeError:
			return None
		if not isinstance(payload, dict):
			return None
		repository_payload = (payload.get("data") or {}).get("repository") if isinstance(payload.get("data"), dict) else None
		if not isinstance(repository_payload, dict):
			return None
		errors = payload.get("errors") or []
		not_found_aliases: set[str] = set()
		for error in errors if isinstance(errors, list) else []:
			if not isinstance(error, dict) or error.get("type") != "NOT_FOUND":
				return None
			for path_item in error.get("path") or []:
				if isinstance(path_item, str):
					not_found_aliases.add(path_item)
		for number in chunk:
			alias = f"i{number}"
			node = repository_payload.get(alias)
			if isinstance(node, dict) and node.get("state") in ("OPEN", "CLOSED"):
				if with_reason:
					reason = node.get("stateReason")
					states[number] = (node["state"], reason if isinstance(reason, str) else None)
				else:
					states[number] = node["state"]
			elif node is None and alias in not_found_aliases:
				states[number] = ("NOT_FOUND", None) if with_reason else "NOT_FOUND"
			else:
				return None
	return states


_STATES_NOT_PREFETCHED: Any = object()


def _resume_must_fix_holds(repository: str, owner: str, repo_name: str, workflow_name: str, default_branch: str, candidates: list[tuple[int, str, int, int]], prefetched_states: Any = _STATES_NOT_PREFETCHED) -> int:
	"""Dispatch one review per resumable must-fix hold; returns the dispatch count.

	prefetched_states (issue #12765): {issue: state} from the batched read
	main() shares with the security-hold part, or None when that read failed.
	"""
	if not candidates:
		return 0
	states: dict[int, str] = {}
	if any(issue_number > 0 for _, _, issue_number, _ in candidates):
		if prefetched_states is _STATES_NOT_PREFETCHED:
			fetched = _issue_states(owner, repo_name, [issue_number for _, _, issue_number, _ in candidates])
		else:
			fetched = prefetched_states
		if fetched is None:
			for pr_number, head_sha, issue_number, _ in candidates:
				if issue_number > 0:
					_log(f"pr={pr_number} head={head_sha} kind=must_fix_hold issue={issue_number} outcome=skip reason=issue_state_unavailable")
			candidates = [item for item in candidates if item[2] == 0]
		else:
			states = fetched
	dispatched = 0
	for pr_number, head_sha, issue_number, attempt in candidates:
		if issue_number > 0 and states.get(issue_number) == "OPEN":
			_log(f"pr={pr_number} head={head_sha} kind=must_fix_hold issue={issue_number} outcome=skip reason=issue_open")
			continue
		dispatch_result = _run_gh([
			"workflow", "run", workflow_name, "--repo", repository, "--ref", default_branch,
			"-f", f"pr_number={pr_number}", "-f", "allow_workflow_edits=false", "-f", "force_rb_judge=true",
		])
		if dispatch_result.returncode != 0:
			_log(f"pr={pr_number} head={head_sha} kind=must_fix_hold issue={issue_number} outcome=dispatch_failed")
			print(f"::warning::Could not dispatch {workflow_name} for the must-fix hold on PR #{pr_number}; the next scheduled sweep retries.", flush=True)
			continue
		if issue_number > 0:
			reason_text = f"its must-fix follow-up issue #{issue_number} is closed"
		else:
			reason_text = "the review could not read its must-fix follow-up state"
		marker_body = (
			f"Scheduled a review re-run because {reason_text}.\n\n"
			f"<!-- ai:must-fix-hold-dispatch:v1 head={head_sha} issue={issue_number} attempt={attempt} -->"
		)
		marker_state = "posted" if _post_dispatch_marker(repository, pr_number, marker_body) else "failed"
		_log(f"pr={pr_number} head={head_sha} kind=must_fix_hold issue={issue_number} outcome=dispatched marker={marker_state}")
		if marker_state == "failed":
			# The per-head cap and the issue=0 spacing count posted markers only.
			print(f"::warning::Dispatched {workflow_name} for the must-fix hold on PR #{pr_number} (head {head_sha}) but could not record the dispatch marker; the next sweep may dispatch it again.", flush=True)
		dispatched += 1
	return dispatched


def _normalize_rest_comments(comments: list[dict]) -> list[dict]:
	"""Strip valid comment signatures (REST shape) locally, or return comments."""
	secret = os.environ.get("AI_COMMENT_SIGNING_SECRET", "")
	if not secret:
		return comments
	try:
		import importlib.util
		module_path = Path(__file__).resolve().with_name("comment_signature.py")
		spec = importlib.util.spec_from_file_location("_sweep_comment_signature", module_path)
		if spec is None or spec.loader is None:
			return comments
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return [module.normalize_comment(comment, secret) for comment in comments]
	except Exception:  # noqa: BLE001 - fail toward the raw comments
		return comments


def _tracker_entry_done(repository: str, tracker: int, pr_number: int, logins: Any) -> bool | None:
	"""True when the operator-step entry review-live-copy-<pr> on tracker is done.

	Issue #12765. The newest comment by a trusted login whose first line is the
	entry marker decides, with the rules of scripts/operator_step_issue.py: a
	done / resolved line, or no `- [ ]` row. None on a failed read or when the
	operator_step_issue module cannot be loaded (fail open: no dispatch).
	"""
	try:
		import importlib.util
		module_path = Path(__file__).resolve().with_name("operator_step_issue.py")
		spec = importlib.util.spec_from_file_location("_sweep_operator_step_issue", module_path)
		if spec is None or spec.loader is None:
			return None
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		done_patterns = (module.DONE_RE, module.DONE_HEAD_RE, module.RESOLVED_RE)
	except Exception:  # noqa: BLE001 - fail open, the PR stays held
		return None
	pages = _gh_json(["api", "--paginate", "--slurp", f"repos/{repository}/issues/{tracker}/comments?per_page=100"])
	if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
		return None
	comments = _normalize_rest_comments([comment for page in pages for comment in page if isinstance(comment, dict)])
	first_line = f"<!-- ai:operator-step:entry key=review-live-copy-{pr_number} -->"
	allowed = set(logins or ())
	newest: dict | None = None
	for comment in comments:
		user = comment.get("user") or {}
		body = comment.get("body")
		comment_id = comment.get("id")
		if not isinstance(user, dict) or user.get("login") not in allowed or not isinstance(body, str) or not isinstance(comment_id, int):
			continue
		if body.replace("\r\n", "\n").split("\n", 1)[0].strip() != first_line:
			continue
		if newest is None or comment_id > newest["id"]:
			newest = comment
	if newest is None:
		return False
	raw_lines = newest["body"].replace("\r\n", "\n").split("\n")
	if any(pattern.match(line.strip()) for line in raw_lines for pattern in done_patterns):
		return True
	return not any(line.startswith("- [ ]") for line in raw_lines)


def _resume_security_holds(repository: str, workflow_name: str, default_branch: str, candidates: list[tuple[int, str, int, int, int]], states: dict[int, Any] | None, tracker_logins: Any) -> int:
	"""Dispatch one review per security-hold key whose follow-up is done; returns the count."""
	dispatched = 0
	# Keyed by (tracker, pr): the tracker issue is shared by every PR of the
	# repository and _tracker_entry_done reads the PR's own
	# review-live-copy-<pr> entry (issue #12765).
	tracker_done: dict[tuple[int, int], bool | None] = {}
	for pr_number, head_sha, followup, tracker, attempt in candidates:
		prefix = f"pr={pr_number} head={head_sha} kind=security_hold followup={followup} tracker={tracker}"
		if followup > 0:
			if states is None or followup not in states:
				_log(f"{prefix} outcome=skip reason=issue_state_unavailable")
				continue
			state, reason = states[followup]
			if state == "OPEN":
				_log(f"{prefix} outcome=skip reason=followup_open")
				continue
			if state != "CLOSED" or reason != "COMPLETED":
				_log(f"{prefix} outcome=skip reason=followup_not_completed")
				continue
			reason_text = f"its security follow-up issue #{followup} is closed as completed"
		else:
			tracker_key = (tracker, pr_number)
			if tracker_key not in tracker_done:
				tracker_done[tracker_key] = _tracker_entry_done(repository, tracker, pr_number, tracker_logins)
			if tracker_done[tracker_key] is None:
				_log(f"{prefix} outcome=skip reason=tracker_unavailable")
				continue
			if not tracker_done[tracker_key]:
				_log(f"{prefix} outcome=skip reason=tracker_open")
				continue
			reason_text = f"its operator-step entry on tracker issue #{tracker} is done"
		# No force_rb_judge: that input skips the reviewers and the editor, so
		# the run could never write the release (issue #12765). The dispatch
		# marker posted right after it re-arms the gate's same-head skips for
		# one review (security_hold_resume); the gate reads the comments only
		# after the dispatched run's gate job has started.
		dispatch_result = _run_gh([
			"workflow", "run", workflow_name, "--repo", repository, "--ref", default_branch,
			"-f", f"pr_number={pr_number}", "-f", "allow_workflow_edits=false",
		])
		if dispatch_result.returncode != 0:
			_log(f"{prefix} outcome=dispatch_failed")
			print(f"::warning::Could not dispatch {workflow_name} for the security hold on PR #{pr_number}; the next scheduled sweep retries.", flush=True)
			continue
		marker_body = (
			f"Scheduled a full review of this head because {reason_text}; the security hold ends only when that review no longer raises the finding.\n\n"
			f"<!-- ai:security-hold-dispatch:v1 head={head_sha} followup={followup} tracker={tracker} attempt={attempt} -->"
		)
		marker_state = "posted" if _post_dispatch_marker(repository, pr_number, marker_body) else "failed"
		_log(f"{prefix} outcome=dispatched marker={marker_state}")
		if marker_state == "failed":
			print(f"::warning::Dispatched {workflow_name} for the security hold on PR #{pr_number} (head {head_sha}) but could not record the dispatch marker; the next sweep may dispatch it again.", flush=True)
		dispatched += 1
	return dispatched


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


def _window_has_security_hold_line(pr_payload: Any, logins: Any) -> bool:
	"""True when a trusted comment in the fetched window carries an
	`ai:security-hold` / `ai:final-merge-security-hold` marker (issue #12765)."""
	comments_payload = pr_payload.get("comments") if isinstance(pr_payload, dict) else None
	nodes = comments_payload.get("nodes") if isinstance(comments_payload, dict) else None
	if not isinstance(nodes, list):
		return False
	allowed = set(logins or ())
	return any(
		isinstance(node, dict) and _author_matches(node, allowed) and isinstance(node.get("body"), str)
		and ("<!-- ai:security-hold" in node["body"] or "<!-- ai:final-merge-security-hold:v1 " in node["body"])
		for node in nodes
	)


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
	security_enabled = os.environ.get("SINGLE_ISSUE_SECURITY_PASS_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
	# Issue #12533: the must-fix resume runs even with the security pass off;
	# REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false turns it off, as it turns off
	# the hold itself.
	must_fix_enabled = os.environ.get("REVIEW_UNREACHABLE_FOLLOWUP_ENABLED", "true").strip().lower() not in {"false", "0", "no", "off"}
	if not security_enabled and not must_fix_enabled:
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
	must_fix_pending: list[tuple[int, str, int, int]] = []
	security_hold_pending: list[tuple[int, str, int, int, int]] = []
	must_fix_logins = frozenset({trusted_login, *sweep_marker_logins})
	sweep_default_branch = ""
	history_reads = 0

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
		sweep_default_branch = default_branch
		for pr_payload in pull_requests.get("nodes") or []:
			comments_page = (pr_payload.get("comments") or {}).get("pageInfo") if isinstance(pr_payload, dict) and isinstance(pr_payload.get("comments"), dict) else None
			window_truncated = (isinstance(pr_payload, dict) and isinstance(pr_payload.get("number"), int)
				and isinstance(comments_page, dict) and comments_page.get("hasPreviousPage") is True)
			history_fetched = False
			history_nodes: list[dict] | None = None
			if must_fix_enabled:
				# Issue #12533: same page, no extra read.
				normalized_payload = _normalize_signed_nodes(pr_payload)
				must_fix_pending.extend(must_fix_hold_candidates(normalized_payload, must_fix_logins, now))
				# Issue #12765: same page; a truncated window gets one full-history
				# read (shared with the stale check below), capped per tick.
				security_payload = normalized_payload
				# The read is the one the stale check below makes anyway (no
				# current-head result in the window), or the window shows a trusted
				# security-hold line (a record, release, dispatch or final-merge
				# marker) whose record may sit further back.
				if (window_truncated and pr_payload.get("isDraft") is not True
					and (not _has_current_head_result(pr_payload, trusted_login, sweep_marker_logins)
						or _window_has_security_hold_line(normalized_payload, must_fix_logins))):
					if history_reads < SECURITY_HOLD_HISTORY_MAX_READS:
						history_reads += 1
						history_fetched = True
						history_nodes = _full_comment_nodes(repository, pr_payload["number"])
						if history_nodes is None:
							_log(f"pr={pr_payload['number']} kind=security_hold outcome=skip reason=comment_history_unavailable")
						else:
							security_payload = _normalize_signed_nodes({**pr_payload, "comments": {"nodes": history_nodes}})
					else:
						_log(f"pr={pr_payload['number']} kind=security_hold outcome=window_only reason=history_read_cap")
				if not (history_fetched and history_nodes is None):
					security_hold_pending.extend(security_hold_release_candidates(security_payload, must_fix_logins, now))
			if not security_enabled:
				continue
			candidate = stale_candidate(pr_payload, trusted_login, stale_hours, now, sweep_marker_logins)
			# Issue #11426: the transient-hold check sees the full history whenever
			# it was fetched below, so a hold marker or earlier transient dispatch
			# marker beyond the newest 100 comments still counts (no extra read).
			transient_payload = pr_payload
			if (candidate is None and window_truncated
				and not _has_current_head_result(pr_payload, trusted_login, sweep_marker_logins)):
				# The findings marker may sit beyond the latest 100 comments.
				full_nodes = history_nodes if history_fetched else _full_comment_nodes(repository, pr_payload["number"])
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

	if security_hold_pending and sweep_default_branch:
		# Issue #12765: one batched state read for both parts (with stateReason).
		state_numbers = [issue_number for _, _, issue_number, _ in must_fix_pending if issue_number > 0]
		state_numbers += [followup for _, _, followup, _, _ in security_hold_pending if followup > 0]
		shared_states = _issue_states(owner, repo_name, state_numbers, with_reason=True) if state_numbers else {}
		if must_fix_pending:
			must_fix_states = None if shared_states is None else {number: value[0] for number, value in shared_states.items()}
			dispatched += _resume_must_fix_holds(repository, owner, repo_name, workflow_name, sweep_default_branch, must_fix_pending, prefetched_states=must_fix_states)
		dispatched += _resume_security_holds(repository, workflow_name, sweep_default_branch, security_hold_pending, shared_states, must_fix_logins)
	elif must_fix_pending and sweep_default_branch:
		dispatched += _resume_must_fix_holds(repository, owner, repo_name, workflow_name, sweep_default_branch, must_fix_pending)
	_log(f"outcome=complete dispatched={dispatched}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
