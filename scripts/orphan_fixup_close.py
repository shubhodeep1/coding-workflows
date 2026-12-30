#!/usr/bin/env python3
"""Pick the open unblock fix-up issues whose source issue is already closed.

The unblock judge files a fix-up issue (`descope` / `operator step`) for a
blocked item and the item waits on it (scripts/unblock_actions.py
`_fixup_body`). The fix-up's first body line records the item it serves:
`<!-- ai:unblock-fixup:v1 item=<n> round=<r> -->`. When the item is closed
some other way (the pipeline found the work already done, a person closed it,
a re-issue replaced it), nothing waits on the fix-up any more, yet it stays
open: it is blocked itself, the judge files a fix-up of that fix-up, and the
chain grows (17 deep in one consumer repo). This script decides, offline,
which of those open fix-ups the poller may close.

The poller (`close_orphan_fixup_chains_sweep` in
scripts/orchestrate_poll_process.sh, wired into `run_unblock_scan`) fetches
the inputs and executes the closes; this script only decides.

  select --issues-file PATH --trusted-login LOGIN --now ISO8601
         [--parents-file PATH] [--max 5] [--grace-minutes 60] [--pr-parents]
  sweep-select --issues-file PATH --trusted-login LOGIN --now ISO8601
         [--parents-file PATH] [--closed-heals-file PATH] [--grace-minutes 60]
         [--findings-merged-hours 24] [--comments-file PATH]
  timeline-check --timeline-file PATH [--require-no-linked-pr]

`select` inputs:
  --issues-file    JSON array of the open issues (no pull requests): number,
                   labels (names), author_login, body (the first 400
                   characters are enough: the marker is the first line).
                   Output of one paginated REST list of open issues.
  --parents-file   JSON object keyed by item number (string) with the state of
                   every item a fix-up names that is not in --issues-file:
                   `{"type": "Issue"|"PullRequest", "state", "state_reason",
                   "closed_at"}`; a number whose lookup returned null is
                   absent or null. From one aliased GraphQL query.

An open issue is a candidate fix-up only when ALL hold:
  - its body's first line is exactly the fix-up marker, and the item it names
    is another issue (not itself, not a pull request);
  - its author is --trusted-login, the pipeline's own identity, so a marker
    quoted by anyone else does nothing;
  - it is not an orchestrator project issue or child (`ai:orchestrator-tracking`,
    `ai:orchestrator-managed`: the project state machine owns those);
  - every label it carries is in IDLE_LABELS, so nothing is implementing,
    planning, clarifying, validating or in review on it.
A candidate is closed when its item is closed (any close reason: completed,
not planned or duplicate; the fix-up only ever existed to clear that item's
block), and the item has been closed for at least --grace-minutes (a person
who reopens a wrongly closed item keeps its fix-up). When the item is itself
an open candidate, the fix-up is closed when that item is: the whole chain
goes in one pass, nearest the closed root first, so a closed parent is never
left behind an open child. An open item that is not a candidate (a real task,
or a fix-up that is in flight) keeps its fix-up. Re-issues, follow-ups
(`Accepted with this follow-up`) and `Source issue` / `Parent issue` links are
new work, not fix-ups, and are never matched; a review-blocked follow-up's
`Parent issue` line may name a pull request (#12544) and is not matched
either. Only the first-line fix-up marker counts.

Output of `select`: one JSON line
`{"close": [{"number", "parent", "root", "depth", "root_reason", "chain"}],
  "need_parents": [n], "skipped": {<reason>: <count>}}`
`close` is ordered by depth then number and cut to --max (0 closes nothing;
the cut ones count as `over_cap`). `need_parents` lists the items to look up
and pass back in --parents-file; fix-ups waiting on them count as
`parent_unknown` until then. `root` is the closed issue the chain ends at.

`timeline-check` reads the issue's timeline (the array
`_issue_timeline_with_cross_refs_json` prints) and prints
`{"ok": bool, "reason": s}`. It refuses a fix-up with an open or unreadable
linked pull request (also one in another repository, recognised by its
`/pull/` html_url in the REST shape, or by a non-null state in the GraphQL
shape, which has no html_url), or a cross-reference whose source could
not be resolved (null number), or one that was closed before (it was reopened, so a
person wants it); a timeline that is not an array fails closed.

`--require-no-linked-pr` (issue #10629) also refuses any cross-referenced pull
request, open or closed (`linked_pr`); without it the check is unchanged.

Pull request parents (issue #10629, `select --pr-parents`, off by default):
a fix-up whose item is a pull request closes when that pull request was closed
WITHOUT merging at least --grace-minutes ago (`root_reason` `closed_unmerged`,
`root_type` `PullRequest`). An open pull request keeps it (`parent_open`), a
merged one keeps it (`parent_pr_merged`). Without the flag a pull request
parent stays `parent_not_issue`. Every close row carries `root_type`.

`sweep-select` (issue #10629) decides rules 2 and 3 of the issue orphan sweep
from the same open-issue list (it also needs `title` and `id`):
  - findings issues: title exactly `Review findings the autofix editor cannot
    reach - PR #<n>`, a body line `Refs #<n>` and the trailing
    `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->` marker
    (scripts/review_apply_fixes.sh). The poller reads both from the full body
    into `followup_pr` (marker number) and `refs_prs` (Refs line numbers),
    because the marker sits past the 400-character `body` excerpt; without
    `refs_prs` the Refs line is looked for in `body`.
    PR <n> merged at least --findings-merged-hours ago and the issue carries
    `ai:blocked` / `ai:waiting-on-dependency`: `reroute` (rule
    `findings_parent_merged`). PR closed unmerged at least --grace-minutes ago:
    `close_not_planned` (rule `findings_parent_closed`). `ai:engine-claude` is
    the re-route latch (`already_rerouted`).
    Issue #11010: a merged parent whose base branch (`base_ref`) is not the
    repository's default branch (`default_branch`) and still exists
    (`base_ref_exists` true) is skipped as `parent_on_project_branch`: its
    code is on an orchestrator project branch, not yet on the default branch
    planning reads. The poller reads the three fields in the same aliased
    parent query; when any is missing, or the base branch was deleted (the
    project's final squash merge deletes it), the reroute above applies.
    Whether the base branch still exists stands in for "the parent's merge
    commit is on the default branch": the final merge is a squash, so the
    sub-PR's merge commit never becomes reachable from the default branch
    and a reachability check would skip forever. Two known gaps: a project
    branch left alive after its final merge (branch deletion failed) keeps
    its findings issues skipped until the branch is deleted, and a branch
    deleted without landing (abandoned project) reroutes as before #11010.
    Issue #12092: a findings issue whose full body (`route_body`, which the
    poller fills only when the body carries the route marker) has the
    `<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<n> route=pr_branch blocking=<k> -->`
    marker for its own PR <n> (scripts/dependency_wait_resume.py
    `_routed_body`, #11514) is routed: it never reaches the rule above (a
    marker for another PR skips as `route_marker_mismatch`). Labels must sit
    in ROUTED_IDLE_LABELS (the `ai:engine-claude` latch does not skip it). An
    open PR skips as `parent_open`. A PR merged (on the default branch, as
    above) or closed unmerged at least --grace-minutes ago needs the issue's
    comments: an issue missing from --comments-file (a JSON object mapping
    the issue number string to `[{author, association, body}]`, oldest first)
    joins `need_comments` (at most SWEEP_MAX_COMMENT_LOOKUPS, the rest skip as
    `comments_cap`) and skips as `comments_unknown`; a thread longer than the
    lookup read (`{"truncated": true}`) skips the closed path as
    `comments_truncated`. A pipeline-login comment carrying
    `<!-- ai:issue-orphan-sweep:v1 rule=findings_routed_parent_... issue=<n> `
    skips as `already_handled`, except on a merge whose pipeline pair is still
    in the body (an undo restored it after the comment landed): that reroute
    carries `comment_done: true` (only for a `findings_routed_parent_merged`
    marker, the one the `/reclarify` comment carries) and posts no comment. A
    truncated thread may carry `nodes` (the newest comments read); a trusted
    replacement line among them still decides the closed path. Merged:
    `reroute_route_ended` (rule `findings_routed_parent_merged`) with
    `body_new`, the body without the pipeline's exact
    `- **Target branch:** `<head>`` line and the marker line right after it
    (plus the pipeline routing sentence and blank lines around the pair),
    `body_old`, `remove_labels` (ROUTED_REMOVE_LABELS present) and
    `latch_present`; no exact single pair skips as
    `route_line_not_pipeline`, and another `Target branch:` / `Integration
    branch:` line (a person's) as `branch_line_conflict`. Closed:
    `close_not_planned` (rule `findings_routed_parent_closed`), unless the
    newest trusted comment (pipeline login, or OWNER / MEMBER / COLLABORATOR)
    has a line `Replacement pull request: #<r>` outside code fences; then <r>
    joins `need_parents` (`replacement_unknown`), an open <r> skips as
    `replacement_open`, a merged <r> reroutes as above with `replacement`,
    and a closed <r> closes with `replacement`. Routed parents and
    replacements also go into `need_routed_parents`, the only numbers the
    poller's extra routed rounds look up (plain parents past its first
    batches never use those rounds' slots or calls).
  - heals: an `ai:workflow-heal` issue in `ai:awaiting-approval` or
    `ai:blocked` is `close_duplicate` (rule `heal_superseded`) when a newer
    open pipeline heal has the same fingerprint (`match=fingerprint`), else the
    same workflow and branch from the `Workflow heal: <w> failed on <b>` title
    (`match=workflow_branch`), else a newer closed heal with that key whose
    closer is a merged pull request (`match=workflow_branch_merged_fix`, from
    --closed-heals-file, whose rows also carry `body`). Both title matches set
    `require_no_linked_pr`.
    Only heals whose body starts with a `<!-- workflow-failure-heal:` marker
    line (the pipeline's heal header) count, as candidates and as newer heals.
  Only issues by --trusted-login count, and SWEEP_PROTECTED_LABELS are never
  acted on. Output: `{"actions": [...], "need_parents": [n],
  "need_closed_heals": bool, "skip": [{"number", "rule", "reason"}],
  "need_comments": [n], "need_routed_parents": [n]}`; the poller applies
  ISSUE_ORPHAN_SWEEP_MAX_ACTIONS.

No GitHub API calls and no network (CLAUDE.md §15). Exit 0 ok, 1 bad
arguments, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

FIXUP_MARKER_RE = re.compile(r"^<!-- ai:unblock-fixup:v1 item=([1-9][0-9]{0,9}) round=[1-9][0-9]{0,3} -->[ \t]*$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$")
TRACKING_LABELS = ("ai:orchestrator-tracking", "ai:orchestrator-managed")
# Labels a stuck fix-up carries. `ai:done` is allowed because the timeline
# check below refuses it while a linked pull request is still open.
IDLE_LABELS = frozenset(
	(
		"ai:blocked",
		"ai:scope-blocked",
		"ai:destructive-blocked",
		"ai:needs-human",
		"ai:unblock-closed",
		"ai:security",
		"ai:done",
	)
)
MAX_CHAIN_DEPTH = 64

# Issue #10629: the issue orphan sweep (sweep-select).
SWEEP_PROTECTED_LABELS = frozenset(
	(
		"ai:orchestrator-tracking",
		"ai:orchestrator-managed",
		"ai:operator-step",
		"ai:security-audit",
		"ai:retro",
		"ai:heal-intake-queue",
	)
)
REROUTE_LATCH_LABEL = "ai:engine-claude"
FINDINGS_BLOCK_LABELS = ("ai:blocked", "ai:waiting-on-dependency")
FINDINGS_IDLE_LABELS = frozenset(FINDINGS_BLOCK_LABELS + ("ai:needs-human", "ai:scope-blocked", "ai:unblock-closed"))
HEAL_LABEL = "ai:workflow-heal"
HEAL_WAIT_LABELS = ("ai:awaiting-approval", "ai:blocked")
HEAL_IDLE_LABELS = frozenset(
	(
		HEAL_LABEL,
		"ai:awaiting-approval",
		"ai:blocked",
		"ai:needs-human",
		"ai:scope-blocked",
		"ai:unblock-closed",
		"ai:workflow-heal-escalated",
		"ai:engine-claude",
		"ai:codex",
	)
)
FINDINGS_TITLE_RE = re.compile(r"^Review findings the autofix editor cannot reach - PR #([1-9][0-9]{0,9})$")
REFS_LINE_RE = re.compile(r"^Refs #([1-9][0-9]{0,9})[ \t]*$")
HEAL_FP_LINE_RE = re.compile(r"^<!-- workflow-failure-heal:fp=([0-9a-f]{64}) -->[ \t]*$")
HEAL_TITLE_RE = re.compile(r"^Workflow heal: (?P<w>.{1,120}) failed on (?P<b>\S{1,255})$")
SWEEP_RULE_ORDER = {
	"findings_parent_closed": 0,
	"findings_routed_parent_closed": 1,
	"findings_parent_merged": 2,
	"findings_routed_parent_merged": 3,
	"heal_superseded": 4,
}
SWEEP_MAX_ACTIONS = 100

# Issue #12092: findings issues routed to their pull request's head branch
# (scripts/dependency_wait_resume.py `_routed_body`, #11514). Copies of the
# patterns there (not imported: the poller runs this file as `python3 -I`); a
# test keeps them equal.
ROUTE_MARKER_RE = re.compile(r"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=([1-9][0-9]{0,9}) route=pr_branch blocking=([0-9]{1,6}) -->")
INTEGRATION_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Integration branch:\*\*|Integration branch:)\s*`?\s*([^`\n]+?)\s*`?\s*$",
	re.MULTILINE,
)
TARGET_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Target branch:\*\*|Target branch:)\s*(?:`\s*([^`\n]+?)\s*`(?:\s.*)?|([^`\s]+))\s*$",
	re.MULTILINE,
)
# The exact `Target branch` line `_routed_body` writes right before the route marker.
PIPELINE_TARGET_LINE_RE = re.compile(r"^- \*\*Target branch:\*\* `([^`\n]+)`$")
# The routing sentence both writers (`_routed_body` and scripts/review_apply_fixes.sh)
# put, followed by a blank line, right before that `Target branch` line.
ROUTED_SENTENCE_RE = re.compile(
	r"This follow-up holds [0-9]{1,6} finding\(s\) that keep PR #([1-9][0-9]{0,9}) blocked, so it is fixed on that PR's "
	r"head branch\. Do not wait for PR #([1-9][0-9]{0,9}) to merge\."
)
REPLACEMENT_LINE_RE = re.compile(r"^Replacement pull request: #([1-9][0-9]{0,9})[ \t]*$")
TRUSTED_ASSOCIATIONS = frozenset(("OWNER", "MEMBER", "COLLABORATOR"))
# A failed routed implement run leaves ai:implementation-failed; the routed run
# itself may carry the engine labels, so they do not mean "already re-routed".
# The routed resume is an answer flow (scripts/dependency_wait_resume.py
# `resume_pr_branch`), so a follow-up can wait at ai:awaiting-approval with a
# plan for the ended head branch; the reroute takes that stale gate off too.
ROUTED_IDLE_LABELS = FINDINGS_IDLE_LABELS | frozenset((REROUTE_LATCH_LABEL, "ai:codex", "ai:implementation-failed", "ai:awaiting-approval"))
ROUTED_REMOVE_LABELS = ("ai:blocked", "ai:waiting-on-dependency", "ai:implementation-failed", "ai:awaiting-approval")
ROUTED_DONE_MARKER_RE = re.compile(r"<!-- ai:issue-orphan-sweep:v1 rule=findings_routed_parent_(?:merged|closed) issue=([1-9][0-9]{0,9}) ")
# Only the merged rule's marker rides on the `/reclarify` comment, so only it
# means that comment is already posted (`comment_done`); a close marker does not.
ROUTED_RECLARIFY_MARKER_RE = re.compile(r"<!-- ai:issue-orphan-sweep:v1 rule=findings_routed_parent_merged issue=([1-9][0-9]{0,9}) ")
SWEEP_MAX_COMMENT_LOOKUPS = 20


class UsageError(Exception):
	"""Bad arguments: exit 1."""


class InputError(Exception):
	"""An unreadable input file: exit 2."""


class _Parser(argparse.ArgumentParser):
	def error(self, message: str) -> None:
		raise UsageError(message)


def _read_json(path: str | None, flag: str, default: object) -> object:
	if not path:
		return default
	try:
		return json.loads(Path(path).read_text(encoding="utf-8") or "null")
	except (OSError, UnicodeDecodeError, ValueError) as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc


def _time(value: object) -> dt.datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _label_names(item: dict) -> set[str]:
	names = set()
	for label in item.get("labels") or []:
		name = label.get("name") if isinstance(label, dict) else label
		if isinstance(name, str):
			names.add(name)
	return names


def fixup_item(body: object) -> int | None:
	"""The item a fix-up body's first line names, else None."""
	if not isinstance(body, str):
		return None
	first = body.lstrip("﻿").split("\n", 1)[0].rstrip("\r")
	match = FIXUP_MARKER_RE.match(first)
	return int(match.group(1)) if match else None


def _candidate_parent(issue: dict, trusted_login: str) -> tuple[int | None, str]:
	"""(parent item, "") for a closable-in-principle fix-up, else (None, reason)."""
	parent = fixup_item(issue.get("body"))
	if parent is None:
		return None, "not_fixup"
	if parent == issue.get("number"):
		return None, "self_reference"
	if issue.get("author_login") != trusted_login:
		return None, "untrusted_author"
	labels = _label_names(issue)
	if any(label in labels for label in TRACKING_LABELS):
		return None, "project_issue"
	if not labels <= IDLE_LABELS:
		return None, "in_flight"
	return parent, ""


def select(
	issues: object,
	parents: object,
	trusted_login: str,
	now: dt.datetime,
	limit: int,
	grace: dt.timedelta,
	pr_parents: bool = False,
) -> dict:
	skipped: dict[str, int] = {}

	def skip(reason: str) -> None:
		skipped[reason] = skipped.get(reason, 0) + 1

	issues = [item for item in issues if isinstance(item, dict) and isinstance(item.get("number"), int)] if isinstance(issues, list) else []
	parents = parents if isinstance(parents, dict) else {}
	open_numbers = {item["number"] for item in issues}
	candidates: dict[int, int] = {}
	for issue in issues:
		parent, reason = _candidate_parent(issue, trusted_login)
		if parent is None:
			# Plain issues are not counted; only a marker-bearing one the rules refuse.
			if reason != "not_fixup":
				skip(reason)
			continue
		candidates[issue["number"]] = parent

	need_parents: set[int] = set()
	verdicts: dict[int, tuple[bool, str, int, str, list[int], str]] = {}
	# number -> (closeable, why-not or "", root, root_reason, chain, root_type)

	def resolve(number: int, seen: tuple[int, ...]) -> tuple[bool, str, int, str, list[int], str]:
		if number in verdicts:
			return verdicts[number]
		parent = candidates[number]
		if len(seen) >= MAX_CHAIN_DEPTH or number in seen:
			result = (False, "chain_too_deep_or_cyclic", 0, "", [], "")
		elif parent in open_numbers:
			if parent in candidates:
				ok, why, root, root_reason, chain, root_type = resolve(parent, seen + (number,))
				result = (ok, why, root, root_reason, [parent] + chain, root_type)
			else:
				result = (False, "parent_open", 0, "", [], "")
		else:
			info = parents.get(str(parent))
			if not isinstance(info, dict):
				need_parents.add(parent)
				result = (False, "parent_unknown", 0, "", [], "")
			elif pr_parents and info.get("type") == "PullRequest":
				# Issue #10629: only a pull request closed WITHOUT merging
				# frees its fix-up; open or merged keeps it.
				pr_state = str(info.get("state", "")).upper()
				if pr_state == "MERGED" or info.get("merged") is True:
					result = (False, "parent_pr_merged", 0, "", [], "")
				elif pr_state != "CLOSED":
					result = (False, "parent_open", 0, "", [], "")
				else:
					closed_at = _time(info.get("closed_at"))
					if closed_at is None or now - closed_at < grace:
						result = (False, "parent_closed_recently", 0, "", [], "")
					else:
						result = (True, "", parent, "closed_unmerged", [], "PullRequest")
			elif info.get("type") != "Issue":
				result = (False, "parent_not_issue", 0, "", [], "")
			elif str(info.get("state", "")).upper() != "CLOSED":
				result = (False, "parent_open", 0, "", [], "")
			else:
				closed_at = _time(info.get("closed_at"))
				if closed_at is None or now - closed_at < grace:
					result = (False, "parent_closed_recently", 0, "", [], "")
				else:
					reason = str(info.get("state_reason") or "").lower() or "unknown"
					result = (True, "", parent, reason, [], "Issue")
		verdicts[number] = result
		return result

	chosen = []
	for number in sorted(candidates):
		ok, why, root, root_reason, chain, root_type = resolve(number, ())
		if ok:
			chosen.append((len(chain) + 1, number, candidates[number], root, root_reason, chain, root_type))
		else:
			skip(why)
	chosen.sort()
	out = []
	for depth, number, parent, root, root_reason, chain, root_type in chosen[: max(limit, 0)]:
		out.append({"number": number, "parent": parent, "root": root, "depth": depth, "root_reason": root_reason, "chain": [number] + chain + [root], "root_type": root_type})
	if len(chosen) > len(out):
		skipped["over_cap"] = len(chosen) - len(out)
	return {"close": out, "need_parents": sorted(need_parents), "skipped": skipped}


def _body_lines(body: object) -> list[str]:
	if not isinstance(body, str):
		return []
	return [line.rstrip("\r") for line in body.lstrip("\ufeff")[:400].split("\n")]


def findings_pr(issue: dict) -> int | None:
	"""The pull request a findings issue serves (exact title, matching followup marker and `Refs #<n>` line), else None."""
	title = issue.get("title")
	match = FINDINGS_TITLE_RE.match(title) if isinstance(title, str) else None
	if not match:
		return None
	number = int(match.group(1))
	# The pipeline's own marker (review_apply_fixes.sh), read by the poller from the full body.
	if issue.get("followup_pr") != number or isinstance(issue.get("followup_pr"), bool):
		return None
	refs_prs = issue.get("refs_prs")
	if isinstance(refs_prs, list):
		return number if any(isinstance(n, int) and not isinstance(n, bool) and n == number for n in refs_prs) else None
	for line in _body_lines(issue.get("body")):
		refs = REFS_LINE_RE.match(line)
		if refs and int(refs.group(1)) == number:
			return number
	return None


def heal_fingerprint(body: object) -> str | None:
	"""The fingerprint from the heal body's leading marker block (full-line marker), else None."""
	for line in _body_lines(body):
		if not line.startswith("<!--"):
			break
		match = HEAL_FP_LINE_RE.match(line)
		if match:
			return match.group(1)
	return None


def heal_marked(body: object) -> bool:
	"""True when the heal body starts with a pipeline heal header marker line."""
	lines = _body_lines(body)
	return bool(lines) and lines[0].startswith("<!-- workflow-failure-heal:")


def heal_workflow_branch(title: object) -> tuple[str, str] | None:
	match = HEAL_TITLE_RE.match(title) if isinstance(title, str) else None
	return (match.group("w"), match.group("b")) if match else None


def _issue_id(value: object) -> int | None:
	return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def route_markers(body: object) -> set[int]:
	"""Pull request numbers named by the routed-follow-up markers in *body* (issue #12092)."""
	if not isinstance(body, str):
		return set()
	return {int(match.group(1)) for match in ROUTE_MARKER_RE.finditer(body)}


def route_pair(body: object, pr: int) -> tuple[str | None, str]:
	"""(body without the pipeline's route pair, "") or (None, reason); issue #12092.

	The pair is the exact `- **Target branch:** `<head>`` line directly followed
	by the route marker line for *pr*, as `_routed_body` writes it. Zero or
	several pairs, a route marker left behind, or any other `Target branch:` /
	`Integration branch:` line (one a person wrote) leaves the body alone. The
	pipeline's routing sentence for *pr* and the blank line after it, directly
	above the pair, go too (it points at the ended head branch), and so does
	the blank line after the marker; a sentence a person reworded stays.
	"""
	if not isinstance(body, str):
		return None, "route_line_not_pipeline"
	lines = body.split("\n")
	stripped = [line.rstrip("\r") for line in lines]
	pairs = []
	for index in range(len(stripped) - 1):
		if not PIPELINE_TARGET_LINE_RE.match(stripped[index]):
			continue
		marker = ROUTE_MARKER_RE.fullmatch(stripped[index + 1])
		if marker and int(marker.group(1)) == pr:
			pairs.append(index)
	if len(pairs) != 1:
		return None, "route_line_not_pipeline"
	index = pairs[0]
	rest = "\n".join(stripped[:index] + stripped[index + 2 :])
	if ROUTE_MARKER_RE.search(rest):
		return None, "route_line_not_pipeline"
	if TARGET_BRANCH_LINE_RE.search(rest) or INTEGRATION_BRANCH_LINE_RE.search(rest):
		return None, "branch_line_conflict"
	start, end = index, index + 2
	sentence = ROUTED_SENTENCE_RE.fullmatch(stripped[index - 2]) if index >= 2 and stripped[index - 1] == "" else None
	if sentence and int(sentence.group(1)) == pr and int(sentence.group(2)) == pr:
		start = index - 2
		if end < len(stripped) and stripped[end] == "":
			end += 1
	return "\n".join(lines[:start] + lines[end:]), ""


def _lines_outside_fences(text: str) -> list[str]:
	"""Lines of *text* outside fenced code blocks (copy of scripts/dependency_wait_resume.py's helper)."""
	kept: list[str] = []
	fence = ""
	for line in text.split("\n"):
		stripped = line.strip()
		match = re.match(r"^(`{3,}|~{3,})", stripped)
		if fence:
			if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and stripped == match.group(1):
				fence = ""
			continue
		if match:
			fence = match.group(1)
			continue
		kept.append(line)
	return kept


def routed_comment_state(comments: object, trusted_login: str, issue_number: int, pr: int) -> tuple[str, int | None]:
	"""("already_handled" or "", replacement pull request or None); issue #12092.

	*comments* are oldest first: `{author, association, body}`. Only a comment
	by the pipeline login counts as the once-only marker. A replacement line
	counts from the pipeline login or an OWNER / MEMBER / COLLABORATOR, outside
	code fences, and must name neither *pr* nor the issue itself; the newest wins.
	The replacement is read past the marker too, so a reroute whose marker
	comment landed can be finished without a second comment.
	"""
	replacement = None
	handled = ""
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict):
			continue
		author = comment.get("author")
		body = comment.get("body")
		if not isinstance(body, str):
			continue
		if author == trusted_login:
			for match in ROUTED_DONE_MARKER_RE.finditer(body):
				if int(match.group(1)) == issue_number:
					handled = "already_handled"
		if author != trusted_login and comment.get("association") not in TRUSTED_ASSOCIATIONS:
			continue
		for line in _lines_outside_fences(body):
			found = REPLACEMENT_LINE_RE.match(line.rstrip("\r"))
			if found and int(found.group(1)) not in (pr, issue_number):
				replacement = int(found.group(1))
	return handled, replacement


def routed_reclarify_posted(comments: object, trusted_login: str, issue_number: int) -> bool:
	"""True when a pipeline-login comment carries the merged rule's marker for *issue_number* (issue #12092)."""
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or comment.get("author") != trusted_login or not isinstance(comment.get("body"), str):
			continue
		if any(int(match.group(1)) == issue_number for match in ROUTED_RECLARIFY_MARKER_RE.finditer(comment["body"])):
			return True
	return False


def sweep_select(
	issues: object,
	parents: object,
	closed_heals: object,
	trusted_login: str,
	now: dt.datetime,
	grace: dt.timedelta,
	merged_age: dt.timedelta,
	comments: object = None,
) -> dict:
	"""Rules 2 (findings on merged / closed pull requests) and 3 (superseded heals); see the docstring."""
	issues = [item for item in issues if isinstance(item, dict) and isinstance(item.get("number"), int)] if isinstance(issues, list) else []
	parents = parents if isinstance(parents, dict) else {}
	actions: list[dict] = []
	skips: list[dict] = []
	need_parents: set[int] = set()
	need_closed_heals = False

	def skip(number: int, rule: str, reason: str) -> None:
		skips.append({"number": number, "rule": rule, "reason": reason})

	def action(number: int, rule: str, kind: str, **extra: object) -> None:
		row = {"number": number, "rule": rule, "action": kind, "parent": None, "newer": None, "newer_id": None, "match": None, "require_no_linked_pr": False, "remove_labels": [], "replacement": None, "body_new": None, "body_old": None}
		row.update(extra)
		actions.append(row)

	comments = comments if isinstance(comments, dict) else None
	need_comments: list[int] = []
	# Issue #12092: the subset of need_parents the routed rounds look up.
	need_routed_parents: set[int] = set()

	def merged_ready(info: dict) -> str:
		""""" when a merged pull request is on the default branch and past the grace window, else a skip reason."""
		base_ref = info.get("base_ref")
		default_branch = info.get("default_branch")
		if isinstance(base_ref, str) and isinstance(default_branch, str) and base_ref and default_branch \
			and base_ref != default_branch and info.get("base_ref_exists") is True:
			return "parent_on_project_branch"
		merged_at = _time(info.get("merged_at")) or _time(info.get("closed_at"))
		if merged_at is None or now - merged_at < grace:
			return "merged_recently"
		return ""

	def routed(issue: dict, number: int, pr: int, labels: set[str]) -> None:
		"""Issue #12092: a findings issue routed to PR <pr>'s head branch whose PR has ended."""
		merged_rule = "findings_routed_parent_merged"
		closed_rule = "findings_routed_parent_closed"
		if labels & SWEEP_PROTECTED_LABELS:
			skip(number, merged_rule, "protected")
			return
		# The latch and the engine labels can come from the routed implement
		# run; the once-only marker comment below decides instead.
		if not labels <= ROUTED_IDLE_LABELS:
			skip(number, merged_rule, "in_flight")
			return
		info = parents.get(str(pr))
		if not isinstance(info, dict):
			need_parents.add(pr)
			need_routed_parents.add(pr)
			skip(number, merged_rule, "parent_unknown")
			return
		if info.get("type") != "PullRequest":
			skip(number, merged_rule, "parent_not_pr")
			return
		state = str(info.get("state", "")).upper()
		merged = state == "MERGED" or info.get("merged") is True
		body_new = None
		if merged:
			rule = merged_rule
			why = merged_ready(info)
			if not why:
				body_new, why = route_pair(issue.get("route_body"), pr)
			if why:
				skip(number, rule, why)
				return
		elif state == "CLOSED":
			rule = closed_rule
			closed_at = _time(info.get("closed_at"))
			if closed_at is None or now - closed_at < grace:
				skip(number, rule, "parent_closed_recently")
				return
		else:
			skip(number, merged_rule, "parent_open")
			return
		thread = comments.get(str(number)) if comments is not None else None
		truncated = False
		if isinstance(thread, dict) and thread.get("truncated") is True:
			# More comments than the lookup reads: `nodes` holds the newest ones
			# read (`comments(last: 100)`). They carry the newest trusted
			# replacement line and a recent once-only marker; with no
			# replacement among them the closed path decides nothing below,
			# since an older replacement line could be hidden.
			truncated = True
			nodes = thread.get("nodes")
			thread = nodes if isinstance(nodes, list) else []
		if not isinstance(thread, list):
			if len(need_comments) >= SWEEP_MAX_COMMENT_LOOKUPS:
				skip(number, rule, "comments_cap")
			else:
				need_comments.append(number)
				skip(number, rule, "comments_unknown")
			return
		handled, replacement = routed_comment_state(thread, trusted_login, number, pr)
		remove = [label for label in ROUTED_REMOVE_LABELS if label in labels]

		def reroute(replacement_pr: int | None, new_body: str) -> None:
			# A marker with the pipeline pair still in the body: an earlier
			# `/reclarify` landed but was reported failed, and the undo put the
			# body back. Redo only the body and labels (`comment_done`), never the comment.
			action(
				number, merged_rule, "reroute_route_ended", parent=pr, replacement=replacement_pr, remove_labels=remove,
				body_new=new_body, body_old=issue.get("route_body"), latch_present=REROUTE_LATCH_LABEL in labels,
				comment_done=routed_reclarify_posted(thread, trusted_login, number),
			)

		if merged:
			reroute(None, body_new)
			return
		if replacement is None:
			if truncated:
				skip(number, closed_rule, "comments_truncated")
				return
			if handled:
				skip(number, closed_rule, handled)
				return
			action(number, closed_rule, "close_not_planned", parent=pr)
			return
		rinfo = parents.get(str(replacement))
		if not isinstance(rinfo, dict):
			need_parents.add(replacement)
			need_routed_parents.add(replacement)
			skip(number, closed_rule, "replacement_unknown")
			return
		if rinfo.get("type") != "PullRequest":
			skip(number, closed_rule, "replacement_not_pr")
			return
		rstate = str(rinfo.get("state", "")).upper()
		if rstate == "MERGED" or rinfo.get("merged") is True:
			why = merged_ready(rinfo)
			if not why:
				body_new, why = route_pair(issue.get("route_body"), pr)
			if why:
				skip(number, merged_rule, why)
				return
			reroute(replacement, body_new)
		elif rstate == "CLOSED":
			closed_at = _time(rinfo.get("closed_at"))
			if closed_at is None or now - closed_at < grace:
				skip(number, closed_rule, "parent_closed_recently")
				return
			if handled:
				skip(number, closed_rule, handled)
				return
			action(number, closed_rule, "close_not_planned", parent=pr, replacement=replacement)
		else:
			skip(number, closed_rule, "replacement_open")

	# Rule 2: findings issues the autofix editor could not reach.
	for issue in issues:
		pr = findings_pr(issue)
		if pr is None:
			continue
		number = issue["number"]
		if issue.get("author_login") != trusted_login:
			skip(number, "findings_parent_merged", "untrusted_author")
			continue
		labels = _label_names(issue)
		markers = route_markers(issue.get("route_body"))
		if markers:
			# Issue #12092: routed follow-ups never fall through to the rule below.
			if pr in markers:
				routed(issue, number, pr, labels)
			else:
				skip(number, "findings_parent_merged", "route_marker_mismatch")
			continue
		if labels & SWEEP_PROTECTED_LABELS:
			skip(number, "findings_parent_merged", "protected")
			continue
		if REROUTE_LATCH_LABEL in labels:
			skip(number, "findings_parent_merged", "already_rerouted")
			continue
		if not labels <= FINDINGS_IDLE_LABELS:
			skip(number, "findings_parent_merged", "in_flight")
			continue
		info = parents.get(str(pr))
		if not isinstance(info, dict):
			need_parents.add(pr)
			skip(number, "findings_parent_merged", "parent_unknown")
			continue
		if info.get("type") != "PullRequest":
			skip(number, "findings_parent_merged", "parent_not_pr")
			continue
		state = str(info.get("state", "")).upper()
		if state == "MERGED" or info.get("merged") is True:
			base_ref = info.get("base_ref")
			default_branch = info.get("default_branch")
			if isinstance(base_ref, str) and isinstance(default_branch, str) and base_ref and default_branch \
				and base_ref != default_branch and info.get("base_ref_exists") is True:
				# Issue #11010: merged into a live project branch, not into the
				# default branch the rerouted plan reads; wait for the project.
				skip(number, "findings_parent_merged", "parent_on_project_branch")
				continue
			merged_at = _time(info.get("merged_at")) or _time(info.get("closed_at"))
			if merged_at is None or now - merged_at < merged_age:
				skip(number, "findings_parent_merged", "merged_recently")
				continue
			remove = [label for label in FINDINGS_BLOCK_LABELS if label in labels]
			if not remove:
				skip(number, "findings_parent_merged", "not_blocked")
				continue
			action(number, "findings_parent_merged", "reroute", parent=pr, remove_labels=remove)
		elif state == "CLOSED":
			closed_at = _time(info.get("closed_at"))
			if closed_at is None or now - closed_at < grace:
				skip(number, "findings_parent_closed", "parent_closed_recently")
				continue
			action(number, "findings_parent_closed", "close_not_planned", parent=pr)
		else:
			skip(number, "findings_parent_merged", "parent_open")

	# Rule 3: heals superseded by a newer heal for the same failure.
	heals = []
	for issue in issues:
		labels = _label_names(issue)
		if HEAL_LABEL not in labels or issue.get("author_login") != trusted_login or labels & SWEEP_PROTECTED_LABELS:
			continue
		if not heal_marked(issue.get("body")):
			continue
		heals.append((issue["number"], heal_fingerprint(issue.get("body")), heal_workflow_branch(issue.get("title")), _issue_id(issue.get("id"))))
	closed_rows = []
	if isinstance(closed_heals, list):
		for row in closed_heals:
			if not isinstance(row, dict) or not isinstance(row.get("number"), int) or row.get("author_login") != trusted_login:
				continue
			if str(row.get("stateReason") or "").upper() != "COMPLETED":
				continue
			if row.get("closer_type") != "PullRequest" or row.get("closer_merged") is not True:
				continue
			# The newer heal must carry the pipeline heal header too (closed or open).
			if not heal_marked(row.get("body")):
				continue
			key = heal_workflow_branch(row.get("title"))
			if key is not None:
				closed_rows.append((row["number"], key, _issue_id(row.get("databaseId"))))
	for issue in issues:
		labels = _label_names(issue)
		if HEAL_LABEL not in labels or not any(label in labels for label in HEAL_WAIT_LABELS):
			continue
		number = issue["number"]
		if issue.get("author_login") != trusted_login or not heal_marked(issue.get("body")):
			continue
		fp = heal_fingerprint(issue.get("body"))
		key = heal_workflow_branch(issue.get("title"))
		newer = [heal for heal in heals if heal[0] > number]
		by_fp = [heal for heal in newer if fp is not None and heal[1] == fp]
		by_key = [heal for heal in newer if key is not None and heal[2] == key]
		eligible = not (labels & SWEEP_PROTECTED_LABELS) and labels <= HEAL_IDLE_LABELS
		if not eligible:
			# Logged only when a newer heal exists, so a plain in-flight heal stays quiet.
			if by_fp or by_key:
				skip(number, "heal_superseded", "protected" if labels & SWEEP_PROTECTED_LABELS else "in_flight")
			continue
		if by_fp:
			best = max(by_fp)
			action(number, "heal_superseded", "close_duplicate", newer=best[0], newer_id=best[3], match="fingerprint")
		elif by_key:
			best = max(by_key)
			action(number, "heal_superseded", "close_duplicate", newer=best[0], newer_id=best[3], match="workflow_branch", require_no_linked_pr=True)
		elif key is not None:
			if not isinstance(closed_heals, list):
				need_closed_heals = True
				skip(number, "heal_superseded", "closed_heals_unknown")
				continue
			fixes = [row for row in closed_rows if row[0] > number and row[1] == key]
			if fixes:
				best = max(fixes)
				action(number, "heal_superseded", "close_duplicate", newer=best[0], newer_id=best[2], match="workflow_branch_merged_fix", require_no_linked_pr=True)

	actions.sort(key=lambda row: (SWEEP_RULE_ORDER.get(row["rule"], 9), row["number"]))
	return {"actions": actions[:SWEEP_MAX_ACTIONS], "need_parents": sorted(need_parents), "need_closed_heals": need_closed_heals, "skip": skips, "need_comments": sorted(need_comments), "need_routed_parents": sorted(need_routed_parents)}


def timeline_check(timeline: object, require_no_linked_pr: bool = False) -> dict:
	if not isinstance(timeline, list):
		return {"ok": False, "reason": "timeline_invalid"}
	for event in timeline:
		if not isinstance(event, dict):
			return {"ok": False, "reason": "timeline_invalid"}
		if event.get("event") == "closed":
			return {"ok": False, "reason": "previously_closed"}
	saw_linked_pr = False
	for event in timeline:
		if event.get("event") != "cross-referenced":
			continue
		source = (event.get("source") or {}).get("issue") if isinstance(event.get("source"), dict) else None
		if not isinstance(source, dict):
			continue
		# The GraphQL helper turns a source it could not resolve (an
		# inaccessible or deleted subject) into a placeholder with a null
		# number; it may be a pull request, so fail closed.
		if source.get("number") is None:
			return {"ok": False, "reason": "linked_pr_unreadable"}
		# _issue_timeline_with_cross_refs_json sets `pull_request` to null for a
		# pull request in another repository. The REST shape keeps html_url
		# (it names /pull/); the GraphQL shape has no html_url and gives only
		# pull requests a state (an issue source has state null).
		html_url = source.get("html_url")
		is_pull = bool(source.get("pull_request")) or (isinstance(html_url, str) and "/pull/" in html_url)
		if not is_pull and "html_url" not in source and source.get("state") in ("open", "closed"):
			is_pull = True
		if not is_pull:
			continue
		if source.get("lookup_failed"):
			return {"ok": False, "reason": "linked_pr_unreadable"}
		state = source.get("state")
		if state == "open":
			return {"ok": False, "reason": "open_linked_pr"}
		if state != "closed":
			return {"ok": False, "reason": "linked_pr_state_unknown"}
		saw_linked_pr = True
	if require_no_linked_pr and saw_linked_pr:
		return {"ok": False, "reason": "linked_pr"}
	return {"ok": True, "reason": "ok"}


def build_parser() -> argparse.ArgumentParser:
	parser = _Parser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
	cmd = sub.add_parser("select")
	cmd.add_argument("--issues-file", required=True)
	cmd.add_argument("--parents-file")
	cmd.add_argument("--trusted-login", required=True)
	cmd.add_argument("--now", required=True)
	cmd.add_argument("--max", type=int, default=5)
	cmd.add_argument("--grace-minutes", type=int, default=60)
	cmd.add_argument("--pr-parents", action="store_true")
	orphan = sub.add_parser("sweep-select")
	orphan.add_argument("--issues-file", required=True)
	orphan.add_argument("--parents-file")
	orphan.add_argument("--closed-heals-file")
	orphan.add_argument("--trusted-login", required=True)
	orphan.add_argument("--now", required=True)
	orphan.add_argument("--grace-minutes", type=int, default=60)
	orphan.add_argument("--findings-merged-hours", type=int, default=24)
	orphan.add_argument("--comments-file")
	check = sub.add_parser("timeline-check")
	check.add_argument("--timeline-file", required=True)
	check.add_argument("--require-no-linked-pr", action="store_true")
	return parser


def run(argv: list[str] | None = None) -> dict:
	args = build_parser().parse_args(argv)
	if args.command == "timeline-check":
		return timeline_check(_read_json(args.timeline_file, "--timeline-file", None), args.require_no_linked_pr)
	if not LOGIN_RE.match(args.trusted_login):
		raise UsageError(f"--trusted-login is not a GitHub login: {args.trusted_login!r}")
	now = _time(args.now)
	if now is None:
		raise UsageError(f"--now is not an ISO 8601 time: {args.now!r}")
	for name in ("max", "grace_minutes", "findings_merged_hours"):
		if getattr(args, name, 0) < 0:
			raise UsageError(f"--{name.replace('_', '-')} must not be negative")
	issues = _read_json(args.issues_file, "--issues-file", [])
	if not isinstance(issues, list):
		raise InputError(f"--issues-file {args.issues_file} is not a JSON array")
	if args.command == "sweep-select":
		return sweep_select(
			issues,
			_read_json(args.parents_file, "--parents-file", {}),
			_read_json(args.closed_heals_file, "--closed-heals-file", None) if args.closed_heals_file else None,
			args.trusted_login,
			now,
			dt.timedelta(minutes=args.grace_minutes),
			dt.timedelta(hours=args.findings_merged_hours),
			_read_json(args.comments_file, "--comments-file", None) if args.comments_file else None,
		)
	return select(
		issues,
		_read_json(args.parents_file, "--parents-file", {}),
		args.trusted_login,
		now,
		args.max,
		dt.timedelta(minutes=args.grace_minutes),
		args.pr_parents,
	)


def main(argv: list[str] | None = None) -> int:
	try:
		result = run(argv)
	except UsageError as exc:
		print(json.dumps({"error": str(exc)}))
		return 1
	except InputError as exc:
		print(json.dumps({"error": str(exc)}))
		return 2
	print(json.dumps(result))
	return 0


if __name__ == "__main__":
	sys.exit(main())
