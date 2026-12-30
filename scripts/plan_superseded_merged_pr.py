#!/usr/bin/env python3
"""Decide, before the planning model runs, whether a CI-repair issue is superseded.

Issue #7216 (follow-up of #7185). A check-failure triage issue names a pull
request and the check that failed on it. When that pull request has already
merged and the named check passed on its final head, the failure is fixed:
planning edits to the pull request's former head branch would recreate the
#7185 loop. `plan.yml` runs this helper from the verified support checkout
(`python3 -I -B`, never the branch checkout, #7159) and acts on its JSON.

Eligibility (clarification Q1):
  * direct: the issue carries `ai:check-triage`, its author is the pipeline
    login or OWNER/MEMBER/COLLABORATOR, and the header of its body (the text
    before the first `---` rule that scripts/check_failure_triage.sh writes)
    has a Pull request line for this repository whose number matches the
    `check-failure-triage:pr=` marker;
  * lineage: the issue was written by the pipeline login and names its source
    with a re-issue reference ("Re-issued from #N", "Re-issued by the unblock
    judge from #N", "- Replaces: #N"). Follow-up references ("Accepted with
    this follow-up ...", "- Parent issue:", "- Source issue:", unblock fix-up
    markers) are not followed: they mark different work, and following them
    would close #7216 itself. A review-blocked follow-up's `- Parent issue:`
    line may name a pull request (#12544, when the PR had no linked issue);
    it is still never followed, so such a follow-up is not a candidate. Every branch of the walk must end at a trusted
    triage issue, and all of them must name the same pull request and check;
    anything else plans as usual.

Titles and free prose are never parsed. Every read failure, bound overrun or
unclear state returns outcome `plan`, so planning runs unchanged (fail open).

Outcomes:
  superseded              merged, and the check succeeded on the final head
  merged_check_not_passed merged, and the check failed or is still pending
  plan                    anything else (reason says why)

CLI:
  plan_superseded_merged_pr.py classify --issue-meta-file F --repo OWNER/NAME
      --pipeline-login LOGIN --out JSON
  plan_superseded_merged_pr.py not-planned --output-file F --comments-file F
      --issue-meta-file F --repo OWNER/NAME --pipeline-login LOGIN --out JSON
  plan_superseded_merged_pr.py heal-refile --output-file F --comments-file F
      --issue-meta-file F --repo OWNER/NAME --pipeline-login LOGIN --out JSON
Exit 0 when the JSON was written, 2 on bad arguments, 1 on internal error.

not-planned (issue #11134) runs after the planner, only on a blocked plan. It
reads one `PLAN_OUTCOME: not_planned question=Q<n> option=<L> reason=...` line
from the fence-stripped planner output and checks it against the trusted
thread: the latest `/answer` (OWNER/MEMBER/COLLABORATOR or the pipeline login)
must pick that option for that question in the newest trusted
clarification-questions comment before it; an automatic answer (a `[...]`
token on its `/answer` line) must pick the RECOMMENDED option; and the
option's own text must say no work is built. Outcome `not_planned` carries
the issue comment to post; anything else is outcome `plan` with a reason, and
the workflow keeps today's blocked path (fail closed). No GitHub API calls.
Issue #12543: on an `ai:workflow-heal` issue (not orchestrator-routed) an
option that fails only the work-word check still closes when its no-work
phrase stands in its own sentence, every sentence with a work word is
descriptive (no imperative, no reader/this-issue address, no own number), it
has no re-file wording, the question, option and rationale have no
outside-the-heal-scope wording, and the answer's own RATIONALE entry for the
question (never the picked-option fallback) says plainly that nothing is to be
built and asks for no work in any sentence or `;` clause (no obligation or
re-file wording, no imperative work clause).

heal-refile (issue #11636) runs after not-planned refused with
`option_not_no_work`. It reuses every not-planned check, then requires the
`ai:workflow-heal` label, no orchestrator/integration routing, an option that
still says close or build nothing, and exact repo file paths in the picked
option or its rationale. It skips with `decision_no_work` when the answer's
own RATIONALE entry for that question says nothing is to be built (same check
as the close) and there is no re-file wording in the option and no
outside-the-heal-scope wording in the question, option or rationale, and with `no_refile_statement` unless the option has re-file wording or the
question, option or rationale says the fix lies outside the heal scope (#12543).
Paths under `analysis/`, and paths followed by an audit-report line reference,
are evidence and never scope. Outcome `refile` carries the new issue's title, body
(files_touched first, `- Source issue: #N` footer, `<!-- ai:heal-refile:v1
source=N -->` last) and engine label; anything else is `skip` with a reason.
No GitHub API calls.

heal-scope-refile (issue #12597) runs after plan auto-approval held a
workflow-heal plan as `heal_scope_plan_out_of_scope`. Outcome `refile` carries
a normal issue whose files_touched block lists only `tests/**`,
`changelog.d/*` and `agents.d/*` (no automation path, so its plan is held
until a maintainer grants exact paths), the held plan as neutralized
blockquote text capped at 20,000 characters, the hold's path list, the heal
diagnosis, a `- Source issue: #N` footer and `<!-- ai:heal-scope-refile:v1
heal=N plan_comment=<id> -->` last. Outcome `exists` names the re-file a
pipeline-login `heal=N new=M` marker comment already records; anything else
is `skip` with a reason. No GitHub API calls.
  plan_superseded_merged_pr.py heal-scope-refile --issue-meta-file F
      --comments-file F --plan-file F --plan-comment-id ID --repo OWNER/NAME
      --pipeline-login LOGIN --out JSON

GitHub API cost of classify (candidates only): at most ftsg.ORIGIN_MAX_ISSUES issue reads,
one pull request read, and one check-run read or two workflow-run reads.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

# python3 -I drops the script directory from sys.path; import the sibling
# guard from this file's own (trusted support) directory only.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import files_touched_scope_guard as ftsg  # noqa: E402

TRIAGE_LABEL = "ai:check-triage"
SECURITY_LABEL = "ai:security"
MARKER_PREFIX = "<!-- ai:plan-superseded:v1"

# Re-issue references, taken from ftsg.ORIGIN_REFERENCE_PATTERNS by pattern
# text so each pattern keeps one definition. Drift fails the import, and the
# workflow then plans as usual.
_REISSUE_PATTERN_TEXTS = (
	r"Re-issued from\s+#([1-9][0-9]{0,9})\b",
	r"Re-issued by the unblock judge from #([1-9][0-9]{0,9})\b",
	r"^-\s*Replaces:\s*#([1-9][0-9]{0,9})\b",
)
REISSUE_REFERENCE_PATTERNS = tuple(
	pattern for pattern in ftsg.ORIGIN_REFERENCE_PATTERNS if pattern.pattern in _REISSUE_PATTERN_TEXTS
)
if len(REISSUE_REFERENCE_PATTERNS) != len(_REISSUE_PATTERN_TEXTS):
	raise RuntimeError("files_touched_scope_guard re-issue reference patterns changed")

# A reference counts only at the start of a line (optionally after the
# `**⚠️ ` emphasis stall recovery writes), so a reference buried in prose does
# not start a walk.
_REFERENCE_LINE_PREFIX_CHARS = " \t*>⚠️"

TRIAGE_PR_MARKER_RE = re.compile(r"<!--\s*check-failure-triage:pr=([1-9][0-9]{0,9})\s*-->")
HEADER_RULE_RE = re.compile(r"^---\s*$", re.MULTILINE)
PR_LINE_RE = re.compile(
	r"^- \*\*Pull request:\*\* https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,9}) \(`[^`\n]*`\)[ \t]*$",
	re.MULTILINE,
)
CHECK_LINE_RE = re.compile(r"^- \*\*Failing check:\*\* `([^`\n]{1,200})` \(conclusion: `[^`\n]*`\)[ \t]*$", re.MULTILINE)
CHECK_RUN_ID_RE = re.compile(r"^- \*\*Check run id:\*\* `([0-9]{1,20})`[ \t]*$", re.MULTILINE)
DETAILS_RE = re.compile(
	r"^- \*\*Check details:\*\* https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/actions/runs/([0-9]{1,20})\S*[ \t]*$",
	re.MULTILINE,
)
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _safe_text(value: object, limit: int = 120) -> str:
	"""Printable ASCII only, no markdown/HTML/mention characters, capped."""
	text = "".join(ch for ch in str(value) if 32 <= ord(ch) < 127 and ch not in "`<>@[]|\\")
	return " ".join(text.split())[:limit]


def _labels(meta: dict) -> set[str]:
	names: set[str] = set()
	for label in meta.get("labels") or []:
		if isinstance(label, dict) and isinstance(label.get("name"), str):
			names.add(label["name"])
		elif isinstance(label, str):
			names.add(label)
	return names


def _body(meta: dict) -> str:
	body = meta.get("body")
	return body if isinstance(body, str) else ""


def _author(meta: dict) -> str:
	user = meta.get("user")
	login = user.get("login") if isinstance(user, dict) else ""
	return login if isinstance(login, str) else ""


def _valid_branch(name: object) -> bool:
	return isinstance(name, str) and bool(BRANCH_RE.fullmatch(name)) and ".." not in name


def reissue_references(body: str) -> tuple[list[int], bool]:
	"""Line-start re-issue references, and whether a source is claimed unnamed."""
	numbers: list[int] = []
	for pattern in REISSUE_REFERENCE_PATTERNS:
		for match in pattern.finditer(body):
			line_start = body.rfind("\n", 0, match.start()) + 1
			if body[line_start:match.start()].strip(_REFERENCE_LINE_PREFIX_CHARS):
				continue
			number = int(match.group(1))
			if number not in numbers:
				numbers.append(number)
	return numbers, ftsg.origin_references(body)[1]


def is_candidate(meta: dict) -> bool:
	"""API-free pre-filter: a triage issue, or a body with a re-issue reference."""
	if TRIAGE_LABEL in _labels(meta):
		return True
	numbers, unnamed = reissue_references(_body(meta))
	return bool(numbers) or unnamed


def parse_triage_source(meta: dict, repo: str, pipeline_login: str) -> dict | None:
	"""The pull request and check a trusted triage issue names, or None."""
	if not isinstance(meta, dict) or TRIAGE_LABEL not in _labels(meta):
		return None
	if not ftsg._origin_author_trusted(meta, pipeline_login)[0]:
		return None
	body = _body(meta)
	rule = HEADER_RULE_RE.search(body)
	header = body[: rule.start()] if rule else body
	pr_match = PR_LINE_RE.search(header)
	check_match = CHECK_LINE_RE.search(header)
	marker = TRIAGE_PR_MARKER_RE.search(header)
	if not pr_match or not check_match or not marker:
		return None
	if f"{pr_match.group(1)}/{pr_match.group(2)}".lower() != repo.lower():
		return None
	pr_number = int(pr_match.group(3))
	if int(marker.group(1)) != pr_number:
		return None
	run_id_match = CHECK_RUN_ID_RE.search(header)
	details_run_id = None
	if not run_id_match:
		details = DETAILS_RE.search(header)
		if not details or f"{details.group(1)}/{details.group(2)}".lower() != repo.lower():
			return None
		details_run_id = details.group(3)
	return {
		"pr": pr_number,
		"check_name": check_match.group(1),
		"check_run_id": run_id_match.group(1) if run_id_match else None,
		"details_run_id": details_run_id,
		"source_issue": meta.get("number") if isinstance(meta.get("number"), int) else None,
	}


def resolve_source(meta: dict, repo: str, pipeline_login: str, fetch) -> tuple[str, dict | None, list[int]]:
	"""Find the one triage source of an issue: (status, source, issues read)."""
	direct = parse_triage_source(meta, repo, pipeline_login)
	if direct:
		return "ok", direct, []
	if SECURITY_LABEL in _labels(meta) or _author(meta) != pipeline_login:
		return "no_source", None, []
	numbers, unnamed = reissue_references(_body(meta))
	if unnamed:
		return "origin_unverified", None, []
	if not numbers:
		return "no_source", None, []
	frontier = [(number, 1) for number in numbers]
	seen: list[int] = []
	sources: dict[tuple[int, str], dict] = {}
	while frontier:
		number, depth = frontier.pop(0)
		if number in seen:
			continue
		if depth > ftsg.ORIGIN_MAX_DEPTH or len(seen) >= ftsg.ORIGIN_MAX_ISSUES or fetch is None:
			return "origin_unverified", None, seen
		seen.append(number)
		node = fetch(number)
		if not isinstance(node, dict):
			return "origin_unverified", None, seen
		trusted, pipeline_authored = ftsg._origin_author_trusted(node, pipeline_login)
		if not trusted:
			return "untrusted_origin", None, seen
		source = parse_triage_source(node, repo, pipeline_login)
		if source:
			source["source_issue"] = number
			sources.setdefault((source["pr"], source["check_name"]), source)
			continue
		if pipeline_authored and SECURITY_LABEL not in _labels(node):
			node_numbers, node_unnamed = reissue_references(_body(node))
			if node_unnamed:
				return "origin_unverified", None, seen
			if node_numbers:
				frontier.extend((source_number, depth + 1) for source_number in node_numbers)
				continue
		# A branch that ends anywhere but a triage issue means this issue is
		# not purely a re-issue of the CI repair: plan it.
		return "mixed_lineage", None, seen
	if len(sources) > 1:
		return "ambiguous_source", None, seen
	if not sources:
		return "no_source", None, seen
	return "ok", next(iter(sources.values())), seen


def gh_api_json(args: list[str]) -> object | None:
	"""One `gh api` read; two attempts, None on failure (fail open)."""
	for attempt in range(2):
		try:
			completed = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=60, check=False)
		except (OSError, subprocess.SubprocessError):
			completed = None
		if completed is not None and completed.returncode == 0:
			try:
				return json.loads(completed.stdout)
			except ValueError:
				return None
		if completed is not None and "HTTP 404" in (completed.stderr or ""):
			return None
		if attempt == 0:
			time.sleep(2)
	return None


class _CountingGh:
	def __init__(self, gh):
		self._gh = gh
		self.calls = 0

	def __call__(self, args: list[str]):
		self.calls += 1
		return self._gh(args)


def pr_state(repo: str, pr: int, gh) -> dict | None:
	data = gh([f"repos/{repo}/pulls/{pr}"])
	if not isinstance(data, dict):
		return None
	head = data.get("head") if isinstance(data.get("head"), dict) else {}
	base = data.get("base") if isinstance(data.get("base"), dict) else {}
	head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
	return {
		"merged": bool(data.get("merged_at")),
		"state": data.get("state") if isinstance(data.get("state"), str) else "",
		"head_sha": head.get("sha") if isinstance(head.get("sha"), str) else "",
		"head_ref": head.get("ref") if isinstance(head.get("ref"), str) else "",
		"base_ref": base.get("ref") if isinstance(base.get("ref"), str) else "",
		"head_repo": head_repo.get("full_name") if isinstance(head_repo.get("full_name"), str) else "",
	}


def check_passed_on(repo: str, source: dict, head_sha: str, gh) -> str:
	"""`success`, `failed`, `pending` or `unknown` for the named check on head_sha."""
	if source.get("check_run_id"):
		data = gh(["-X", "GET", f"repos/{repo}/commits/{head_sha}/check-runs",
			"-f", f"check_name={source['check_name']}", "-f", "filter=latest", "-f", "per_page=100"])
		if not isinstance(data, dict) or not isinstance(data.get("check_runs"), list):
			return "unknown"
		runs = [run for run in data["check_runs"] if isinstance(run, dict)]
		total = data.get("total_count") if isinstance(data.get("total_count"), int) else 0
		if not runs or total > len(runs):
			return "unknown"
		if any(run.get("status") != "completed" for run in runs):
			return "pending"
		return "success" if all(run.get("conclusion") == "success" for run in runs) else "failed"
	run_id = source.get("details_run_id")
	if not run_id:
		return "unknown"
	run = gh([f"repos/{repo}/actions/runs/{run_id}"])
	if not isinstance(run, dict):
		return "unknown"
	run_repo = run.get("repository") if isinstance(run.get("repository"), dict) else {}
	workflow_id = run.get("workflow_id")
	if str(run_repo.get("full_name", "")).lower() != repo.lower() or type(workflow_id) is not int:
		return "unknown"
	runs = gh([f"repos/{repo}/actions/workflows/{workflow_id}/runs?head_sha={head_sha}&per_page=1"])
	if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs"), list) or not runs["workflow_runs"]:
		return "unknown"
	newest = runs["workflow_runs"][0]
	if not isinstance(newest, dict):
		return "unknown"
	if newest.get("status") != "completed":
		return "pending"
	return "success" if newest.get("conclusion") == "success" else "failed"


def render_superseded_comment(result: dict) -> str:
	"""Issue comment for a superseded issue; never names the former head branch."""
	check = _safe_text(result["check_name"])
	sha = result["final_head_sha"]
	return "\n".join([
		f"This CI-repair issue is superseded: pull request #{result['pr']} already merged into "
		f"`{result['base_ref']}`, and the failing check `{check}` passed on its final head `{sha[:12]}`.",
		"",
		f"- Source triage issue: #{result['source_issue']}",
		f"- Merged pull request: #{result['pr']}",
		f"- Check: `{check}` (`success` on the final head)",
		"",
		"The pipeline closed this issue as not planned instead of planning edits to the pull request's former head branch. "
		"Reopening the issue does not undo this: while the pull request stays merged with this check passing, the next planning run "
		"closes it again. To plan it anyway, first set the repository variable `PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED` to `false`, "
		"then reopen the issue, replace the `ai:closed` label with `ai:planning`, and reply with `/answer`.",
		"",
		f"{MARKER_PREFIX} pr={result['pr']} head={sha} -->",
	])


def render_merged_facts(result: dict) -> str:
	"""Host-written planner facts when the pull request merged but the check did not pass."""
	check = _safe_text(result["check_name"])
	return "\n".join([
		f"Pull request #{result['pr']} named by this CI-repair issue (source issue #{result['source_issue']}) has already merged into `{result['base_ref']}`.",
		f"Final head SHA: {result['final_head_sha']}",
		f"Check `{check}` on the final head: {result['check_result']}",
		f"The pull request's former head branch is not a valid target; plan against {result['base_ref']}.",
	])


def classify(meta: dict, repo: str, pipeline_login: str, fetch=None, gh=None) -> dict:
	counting = _CountingGh(gh or gh_api_json)
	result: dict = {"outcome": "plan", "reason": "", "source_issue": None, "pr": None, "base_ref": "",
		"head_ref": "", "final_head_sha": "", "check_name": "", "check_result": "", "issues_read": [], "api_calls": 0}

	def done(outcome: str, reason: str = "") -> dict:
		result["outcome"] = outcome
		result["reason"] = reason
		result["api_calls"] = counting.calls + len(result["issues_read"])
		return result

	if not isinstance(meta, dict) or not is_candidate(meta):
		return done("plan", "not_candidate")
	if not isinstance(pipeline_login, str) or not ftsg.LOGIN_RE.fullmatch(pipeline_login):
		return done("plan", "identity_unavailable")
	if fetch is None:
		fetch = lambda number: ftsg.fetch_issue_with_gh(repo, number)  # noqa: E731
	status, source, seen = resolve_source(meta, repo, pipeline_login, fetch)
	result["issues_read"] = seen
	if status != "ok" or source is None:
		return done("plan", status)
	result["source_issue"] = source["source_issue"]
	result["pr"] = source["pr"]
	result["check_name"] = source["check_name"]
	state = pr_state(repo, source["pr"], counting)
	if state is None:
		return done("plan", "pr_read_failed")
	if not state["merged"]:
		return done("plan", "pr_open" if state["state"] == "open" else "pr_closed_unmerged")
	if state["head_repo"].lower() != repo.lower():
		return done("plan", "fork_head")
	if not SHA_RE.fullmatch(state["head_sha"]) or not _valid_branch(state["base_ref"]):
		return done("plan", "pr_read_failed")
	result["final_head_sha"] = state["head_sha"]
	result["base_ref"] = state["base_ref"]
	result["head_ref"] = state["head_ref"] if _valid_branch(state["head_ref"]) else ""
	check_result = check_passed_on(repo, source, state["head_sha"], counting)
	result["check_result"] = check_result
	if check_result == "success":
		done("superseded")
		result["comment_body"] = render_superseded_comment(result)
		return result
	if check_result in ("failed", "pending"):
		done("merged_check_not_passed")
		result["facts"] = render_merged_facts(result)
		return result
	return done("plan", "check_unknown")


# ---------------------------------------------------------------------------
# Issue #11134: answered "build nothing, close as not planned" decisions.
NOT_PLANNED_MARKER_PREFIX = "<!-- ai:plan-not-planned:v1"
NOT_PLANNED_DECISION_LABEL = "ai:not-planned-decision"
TRACKING_LABEL = "ai:orchestrator-tracking"
NOT_PLANNED_TERMINAL_LABELS = ("ai:merged", "ai:closed")
TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
CLARIFICATION_QUESTIONS_MARKER = "<!-- ai:clarification-questions -->"
PLAN_OUTCOME_LINE_RE = re.compile(r"^\s*PLAN_OUTCOME:")
PLAN_OUTCOME_NOT_PLANNED_RE = re.compile(
	r"^\s*PLAN_OUTCOME:\s*not_planned\s+question=Q([1-9][0-9]{0,2})\s+option=([A-Z])\s+reason=(\S.{0,299})$"
)
# Case-insensitive, like plan.yml's trigger gate and its freshness re-read,
# so all three agree on which comment is the latest `/answer`.
ANSWER_COMMAND_RE = re.compile(r"^\s*/answer\b", re.IGNORECASE)
# Any `[...]` token on the `/answer` line marks an automatic answer
# ([auto-answered-by-orchestrator], [auto-answered-by-clarify], ...); an
# unknown future token also counts as automatic, the stricter reading.
AUTO_ANSWER_TOKEN_RE = re.compile(r"^\s*/answer\b[^\n]*\[[^\]\n]+\]", re.IGNORECASE)
# Bounded, positive no-work phrases (review of #11134): whole words only, so
# "no workaround" or "no workers" never match, and "not planned" only as
# "close ... as not planned" in one clause, so "a v2 redesign is not planned"
# does not match. A "build/do/implement nothing" or "no work" phrase counts
# only at the end of its clause (optionally "needed"/"required" and "here"):
# end of text, clause punctuation, or a following "close". Any other
# continuation ("else", "more", "except", "but", "besides", "apart from",
# "beyond", ...) may ask for work, so NO_WORK_QUALIFIED_RE refuses the option
# even when another branch matches. NO_WORK_NEGATED_RE refuses a negated form
# such as "Do not close this as not planned; implement the fix".
_NO_WORK_PHRASE = r"(?:\b(?:build|do|implement)\s+nothing|\bno\s+work)\b"
_NO_WORK_CLAUSE_END = (
	r"(?:\s+(?:is\s+)?(?:needed|required))?(?:\s+here)?"
	r"\s*(?:[.;!?)]|$|,?\s*(?:and\s+)?clos(?:e|es|ing)\b)"
)
NO_WORK_RE = re.compile(
	_NO_WORK_PHRASE + r"(?=" + _NO_WORK_CLAUSE_END + r")"
	r"|\bclos(?:e|es|ing)\b[^.;:!?\n]{0,80}?\bas\s+not[ _]planned\b",
	re.IGNORECASE,
)
NO_WORK_QUALIFIED_RE = re.compile(_NO_WORK_PHRASE + r"(?!" + _NO_WORK_CLAUSE_END + r")", re.IGNORECASE)
NO_WORK_NEGATED_RE = re.compile(
	r"\b(?:do\s+not|don't|don\u2019t|never|not|without|instead\s+of)\s+(?:\w+\s+){0,2}?"
	r"(?:build\s+nothing|clos(?:e|es|ing)\b|no\s+work\b)",
	re.IGNORECASE,
)
# Review of #11134: the "close ... as not planned" branch has no clause-end
# check, so an option that also asks for work ("Close this issue as not
# planned and implement the retry wrapper", or "Implement X and close this
# issue as not planned") would qualify. Refuse any imperative work verb
# anywhere in the option, except inside a "build/implement nothing" phrase.
# Past forms ("already delivered") describe existing state and stay allowed;
# "open a new one" is not a work verb, so that option still qualifies.
# Stems drop a final "e" so "-ing" forms match ("updating"); an optional
# "re-" prefix catches "rewrite"/"rebuild"; "ping" covers "shipping". "port"
# takes no "re-" prefix so "report" is not refused. An over-match only keeps
# the blocked path (fail closed).
NO_WORK_ASKS_FOR_WORK_RE = re.compile(
	r"\b(?:(?:re-?)?(?:implement|build|add|fix|ship|deliver|refactor|extend|edit|updat|chang|remov|delet|migrat|mov"
	r"|renam|replac|restor|wir|writ|creat)|port)(?:e|es|s|ing|ping)?\b(?!\s+nothing\b)",
	re.IGNORECASE,
)

# Issue #12543: a workflow-heal decision of "build nothing" whose option
# explanation carries a descriptive work word ("... writes a `- Replaces:`
# footer") was refused above and then re-filed as new work. These patterns
# let the not-planned close accept such an option on a heal issue only, and
# let heal-refile require an actual re-file statement.
# Re-file / new-issue wording in the picked option.
HEAL_REFILE_STATEMENT_RE = re.compile(
	r"\bre-?fil(?:e|es|ed|ing)\b"
	r"|\b(?:new|separate|follow-?up|another)\s+issue\b"
	r"|\bopen\s+a\s+new\s+one\b"
	r"|\bfile\s+a\s+(?:new|separate)\s+issue\b",
	re.IGNORECASE,
)
# "The fix lies outside the heal scope" (the #11633 form), in the question,
# the option or that question's rationale.
HEAL_REFILE_OUTSIDE_SCOPE_RE = re.compile(
	r"\b(?:outside|beyond)\s+(?:of\s+)?(?:(?:the|this|its|that)\s+)?(?:(?:heal\s+)?issue(?:'s|\u2019s)?\s+)?"
	r"(?:heal(?:'s|\u2019s)?\s+)?scope\b"
	r"|\bout\s+of\s+(?:the\s+)?(?:heal\s+)?scope\b"
	r"|\bnot\s+in\s+(?:the\s+)?heal\s+scope\b",
	re.IGNORECASE,
)
# The rationale says plainly that nothing is to be built.
DECISION_NO_WORK_RATIONALE_RE = re.compile(
	r"\bno\s+code\s+changes?\b"
	r"|\bbuild\s+nothing\b"
	r"|\bnothing\s+to\s+(?:build|fix|change)\b"
	r"|\b(?:works|worked|working|escalated|behaves|behaved)\s+as\s+designed\b",
	re.IGNORECASE,
)
# A rationale match is dropped when one of the up to 3 words before it negates it.
_DECISION_NEGATION_WORD_RE = re.compile(r"^(?:not|never|\w+n['\u2019]t)$", re.IGNORECASE)
_DECISION_WORD_RE = re.compile(r"[A-Za-z]+(?:['\u2019][A-Za-z]+)?")
# `;` does not split: "Build nothing; close this issue as not planned." is one sentence.
_DECISION_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
# Clause boundaries inside a sentence, for the work-request checks only: `;`,
# `,`, a colon followed by whitespace (so `report.md:161` stays whole), a
# spaced hyphen, or an en/em dash. Splitting more only refuses more (fail closed).
_DECISION_CLAUSE_SPLIT_RE = re.compile(r"[;,]\s*|:\s+|\s+-\s+|\s*[\u2013\u2014]\s*")
# A sentence with a work word is an instruction when it addresses the reader
# or this issue.
_DECISION_INSTRUCTION_RE = re.compile(
	r"\b(?:should|must|needs?\s+to|has\s+to|have\s+to|please|let['\u2019]s|we|you|this\s+issue|this\s+heal|here)\b",
	re.IGNORECASE,
)
# A sentence that opens with one of these words (or a work verb) is imperative.
_DECISION_IMPERATIVE_LEAD_WORDS = frozenset((
	"and", "then", "also", "please", "instead", "open", "file", "track", "make", "set", "use", "run", "do",
	"start", "introduce", "ensure", "let", "close", "closing",
))
_DECISION_LEAD_STRIP_RE = re.compile(r"^(?:[\s\-*+>\"'`(\[]|\d+[.)])+")
# A rationale sentence with a work word asks for work when it carries an obligation.
_DECISION_RATIONALE_WORK_ASK_RE = re.compile(
	r"\b(?:should|must|needs?\s+to|has\s+to|have\s+to|ought\s+to|please|let['\u2019]s)\b",
	re.IGNORECASE,
)
# A path cited as evidence: an audit-report line reference right after it.
HEAL_REFILE_AUDIT_LINE_REF_RE = re.compile(r"(?:analysis/)?issue-pr-audit-\d{4}-\d{2}-\d{2}(?:-\d+)?\.md:\d+")
HEAL_REFILE_EVIDENCE_DIR = "analysis/"


def _decision_rationale(questions_text: str, answer_body: str, qid: str) -> str:
	"""The answer's rationale for qid (auto_decisions falls back to the picked option text)."""
	try:
		import auto_decisions  # noqa: PLC0415
	except ImportError:
		return ""
	parsed = auto_decisions.from_answers(questions_text, _answer_text(answer_body))
	return next((str(item.get("why") or "") for item in parsed.get("decisions", [])
		if isinstance(item, dict) and item.get("qid") == qid), "")


def _decision_explicit_rationale(answer_body: str, qid: str) -> str:
	"""The answer's own RATIONALE entry for qid, without the picked-option fallback.

	`auto_decisions.from_answers` fills `why` with the picked option's text when
	the answer has no rationale for qid, so a "Build nothing" option would
	satisfy the no-work rationale check by itself. The no-work checks read only
	this explicit entry; a missing one is "" (fail closed).
	"""
	try:
		import auto_decisions  # noqa: PLC0415
	except ImportError:
		return ""
	_picks, rationales, _setup = auto_decisions._answer_sections(_answer_text(answer_body))
	return str(rationales.get(qid) or "").strip()


def _decision_question_text(questions_text: str, qid: str) -> str:
	"""The question text for qid ("" when it cannot be read)."""
	try:
		import auto_decisions  # noqa: PLC0415
	except ImportError:
		return ""
	questions, _order = auto_decisions._question_blocks(questions_text)
	question = questions.get(qid) if isinstance(questions, dict) else None
	return str(question.get("question") or "") if isinstance(question, dict) else ""


def _rationale_says_no_work(rationale: str) -> bool:
	"""True when the rationale has an un-negated plain no-work statement and asks for no work."""
	text = rationale if isinstance(rationale, str) else ""
	# A rationale that also asks for work ("... as designed, but we must add a
	# check") does not say plainly that nothing is to be built (fail closed).
	# Each clause (`;`, `,`, `: `, dash) is checked on its own ("... as designed;
	# add a guard.", "... as designed: add a guard."), and obligation or re-file
	# wording refuses a clause even without a listed work word ("we should file a
	# new issue to harden ...").
	clauses = [clause for sentence in _DECISION_SENTENCE_SPLIT_RE.split(text)
		for clause in _DECISION_CLAUSE_SPLIT_RE.split(sentence)]
	for part in clauses:
		if _DECISION_RATIONALE_WORK_ASK_RE.search(part) or HEAL_REFILE_STATEMENT_RE.search(part):
			return False
		if not part or not NO_WORK_ASKS_FOR_WORK_RE.search(part):
			continue
		lead = _DECISION_WORD_RE.match(_DECISION_LEAD_STRIP_RE.sub("", part))
		lead_word = lead.group(0) if lead else ""
		if lead_word.lower() in _DECISION_IMPERATIVE_LEAD_WORDS or (lead_word and NO_WORK_ASKS_FOR_WORK_RE.fullmatch(lead_word)):
			return False
	for match in DECISION_NO_WORK_RATIONALE_RE.finditer(text):
		before = _DECISION_WORD_RE.findall(text[max(0, match.start() - 80): match.start()])[-3:]
		if any(_DECISION_NEGATION_WORD_RE.match(word) for word in before):
			continue
		return True
	return False


def _has_refile_statement(question_text: str, option_text: str, rationale: str) -> bool:
	"""Re-file wording in the option, or outside-the-heal-scope wording anywhere in the decision."""
	if HEAL_REFILE_STATEMENT_RE.search(option_text or ""):
		return True
	return any(HEAL_REFILE_OUTSIDE_SCOPE_RE.search(text or "") for text in (question_text, option_text, rationale))


def _sentence_is_instruction(sentence: str, issue_number: int) -> bool:
	lead_text = _DECISION_LEAD_STRIP_RE.sub("", sentence)
	lead = _DECISION_WORD_RE.match(lead_text)
	if lead is None:
		# No readable first word: treat as an instruction (fail closed).
		return True
	word = lead.group(0)
	if word.lower() in _DECISION_IMPERATIVE_LEAD_WORDS or NO_WORK_ASKS_FOR_WORK_RE.fullmatch(word):
		return True
	if _DECISION_INSTRUCTION_RE.search(sentence):
		return True
	# A work clause after `,`, `: ` or a dash that opens with an imperative
	# ("The watchdog escalated as designed: add a guard.") is an instruction too.
	for clause in _DECISION_CLAUSE_SPLIT_RE.split(sentence):
		if not NO_WORK_ASKS_FOR_WORK_RE.search(clause):
			continue
		clause_lead = _DECISION_WORD_RE.match(_DECISION_LEAD_STRIP_RE.sub("", clause))
		clause_word = clause_lead.group(0) if clause_lead else ""
		if clause_word.lower() in _DECISION_IMPERATIVE_LEAD_WORDS or (
			clause_word and NO_WORK_ASKS_FOR_WORK_RE.fullmatch(clause_word)):
			return True
	return bool(re.search(r"#\u2060?" + str(issue_number) + r"(?![0-9])", sentence))


def _option_no_work_sentence_safe(option_text: str, issue_number: object) -> bool:
	"""Whether a refused option still states "build nothing" safely (#12543); False on any doubt.

	(a) the whole option has the bounded no-work phrase, not negated or
	qualified, so only a work word caused the refusal; (b) it has no re-file
	wording; (c) one sentence has the no-work phrase and no work word; (d)
	every sentence with a work word is descriptive: it does not open with an
	imperative, address the reader or this issue, or name this issue's number,
	and it is not itself the no-work sentence.
	"""
	if isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0:
		return False
	text = option_text if isinstance(option_text, str) else ""
	if not NO_WORK_RE.search(text) or NO_WORK_NEGATED_RE.search(text) or NO_WORK_QUALIFIED_RE.search(text):
		return False
	if HEAL_REFILE_STATEMENT_RE.search(text):
		return False
	sentences = [part.strip() for part in _DECISION_SENTENCE_SPLIT_RE.split(text) if part and part.strip()]
	if not any(NO_WORK_RE.search(part) and not NO_WORK_ASKS_FOR_WORK_RE.search(part) for part in sentences):
		return False
	for part in sentences:
		if not NO_WORK_ASKS_FOR_WORK_RE.search(part):
			continue
		if NO_WORK_RE.search(part) or _sentence_is_instruction(part, issue_number):
			return False
	return True


def _heal_no_work_close_allowed(meta: dict, labels: set[str], option_text: str, questions_text: str,
	answer_body: str, qid: str) -> bool:
	"""The heal-only exception to option_not_no_work (#12543); False on any doubt."""
	if HEAL_LABEL not in labels or HEAL_REFILE_MANAGED_LABEL in labels:
		return False
	if HEAL_REFILE_ROUTING_LINE_RE.search(_body(meta)):
		return False
	if not _option_no_work_sentence_safe(option_text, meta.get("number")):
		return False
	# Re-file or outside-the-heal-scope wording anywhere in the decision wins:
	# heal-refile handles it instead of a close.
	if _has_refile_statement(_decision_question_text(questions_text, qid), option_text,
		_decision_rationale(questions_text, answer_body, qid)):
		return False
	return _rationale_says_no_work(_decision_explicit_rationale(answer_body, qid))


def _heal_refile_scope_paths(texts: list[str]) -> list[str]:
	"""ftsg.refile_scope_candidates without paths cited only as evidence (#12543).

	Drops every path under `analysis/`, and a path whose every literal
	occurrence is followed (within 4 characters of whitespace, `(`, `,` or a
	backtick) by an audit-report line reference. A path with no literal
	occurrence is kept.
	"""
	kept: list[str] = []
	for path in ftsg.refile_scope_candidates(texts):
		if path.startswith(HEAL_REFILE_EVIDENCE_DIR):
			continue
		occurrence_re = re.compile(r"(?<![A-Za-z0-9_./-])(?:\./)?" + re.escape(path) + r"(?![A-Za-z0-9_/-])")
		cited_re = re.compile(r"[\s(,`]{0,4}" + HEAL_REFILE_AUDIT_LINE_REF_RE.pattern)
		occurrences = 0
		cited = 0
		for text in texts:
			if not isinstance(text, str):
				continue
			for match in occurrence_re.finditer(text):
				occurrences += 1
				if cited_re.match(text, match.end()):
					cited += 1
		if occurrences and cited == occurrences:
			continue
		kept.append(path)
	return kept


def _comments_from_text(text: str) -> list[dict]:
	"""Flatten paginated comment output (one or more JSON arrays) to comments."""
	decoder, pos, comments = json.JSONDecoder(), 0, []
	while True:
		while pos < len(text) and text[pos].isspace():
			pos += 1
		if pos >= len(text):
			break
		page, pos = decoder.raw_decode(text, pos)
		comments.extend(page if isinstance(page, list) else [])
	return [comment for comment in comments if isinstance(comment, dict)]


def _comment_trusted(comment: dict, pipeline_login: str) -> bool:
	association = comment.get("author_association")
	if isinstance(association, str) and association.upper() in TRUSTED_ASSOCIATIONS:
		return True
	user = comment.get("user")
	login = user.get("login") if isinstance(user, dict) else ""
	return bool(pipeline_login) and login == pipeline_login


def _comment_body(comment: dict) -> str:
	body = comment.get("body")
	return body if isinstance(body, str) else ""


def _answer_text(body: str) -> str:
	"""The answer after the `/answer` command and any `[...]` tokens on its line."""
	text = ANSWER_COMMAND_RE.sub("", body, count=1)
	first, _, rest = text.partition("\n")
	first = re.sub(r"\[[^\]\n]*\]", " ", first)
	return first.strip() + "\n" + rest


def _answer_pick(questions_text: str, answer_text: str, qid: str, auto_decisions) -> str:
	"""The answer's pick for qid: auto_decisions' parser first, then inline `Q<n>: X`."""
	for decision in auto_decisions.from_answers(questions_text, answer_text).get("decisions", []):
		if decision.get("qid") == qid:
			return str(decision.get("pick") or "")
	# Inline answers such as `/answer Q1: A, Q2: B`: every occurrence must agree.
	picks = sorted(set(re.findall(
		r"(?<![A-Za-z0-9])" + re.escape(qid) + r"\s*[:=]\s*\**([A-Z])\**(?![A-Za-z0-9+])", answer_text)))
	return "+".join(picks)


def render_not_planned_comment(result: dict) -> str:
	"""Issue comment for an answered no-work decision; the marker is the last line."""
	source = (
		"an automatic answer that picked the clarify step's RECOMMENDED option"
		if result["answer_source"] == "auto"
		else "a person (a trusted maintainer's `/answer`)"
	)
	lines = [
		"Closed as not planned: the answered clarification decision is to build nothing for this issue.",
		"",
		f"- Reason: {result['reason_text'] or '(none given)'}",
		f"- Question {result['question']}: {result['question_text'] or '(question text unavailable)'}",
		f"- Chosen option {result['option']}: {result['option_text']}",
		f"- Answered by: {source}",
	]
	if result.get("answer_url"):
		lines.append(f"- Answer: {result['answer_url']}")
	lines += [
		"",
		"The pipeline closed this issue instead of planning, because implement cannot close issues. "
		"If this decision is wrong, reopen the issue, remove `ai:closed` and `ai:not-planned-decision`, add `ai:planning`, "
		"and reply with `/reclarify` or a new `/answer`. Set the repository variable `PLAN_NOT_PLANNED_DECISION_CLOSE_ENABLED` "
		"to `false` to turn this close off.",
		"",
		f"{NOT_PLANNED_MARKER_PREFIX} question={result['question']} option={result['option']} -->",
	]
	return "\n".join(lines)


def not_planned_decision(output_text: str, comments: object, meta: object, pipeline_login: str, repo: str = "",
	context: dict | None = None) -> dict:
	"""Verify a planner `PLAN_OUTCOME: not_planned` line against the trusted thread.

	``context`` (issue #11636), when a dict, is filled just before the no-work
	check with the trusted answer and the picked option, so heal_refile_decision
	reuses every check above it. The result and the refusal order are the same
	with or without it.
	"""
	result: dict = {"outcome": "plan", "reason": "", "question": "", "option": "", "answer_source": "",
		"question_text": "", "option_text": "", "reason_text": "", "answer_url": "", "answer_id": "",
		"answer_digest": ""}

	def done(reason: str) -> dict:
		result["outcome"] = "plan"
		result["reason"] = reason
		return result

	text = output_text if isinstance(output_text, str) else ""
	outcome_lines = [line.rstrip() for line in text.splitlines() if PLAN_OUTCOME_LINE_RE.match(line)]
	if not outcome_lines:
		return done("no_marker")
	if len(outcome_lines) != 1:
		return done("marker_invalid")
	marker = PLAN_OUTCOME_NOT_PLANNED_RE.match(outcome_lines[0])
	if not marker:
		return done("marker_invalid")
	qid = f"Q{marker.group(1)}"
	letter = marker.group(2)
	result["question"] = qid
	result["option"] = letter
	result["reason_text"] = _safe_text(marker.group(3), 300)
	if not isinstance(pipeline_login, str) or not ftsg.LOGIN_RE.fullmatch(pipeline_login):
		return done("identity_unavailable")
	if not isinstance(meta, dict):
		return done("issue_not_open")
	state = meta.get("state")
	if not isinstance(state, str) or state.lower() != "open":
		return done("issue_not_open")
	labels = _labels(meta)
	if TRACKING_LABEL in labels:
		# CLAUDE.md section 21: closing a tracking issue stalls its project.
		return done("tracking_issue")
	if any(label in labels for label in NOT_PLANNED_TERMINAL_LABELS):
		return done("terminal_label")
	thread = [comment for comment in comments if isinstance(comment, dict)] if isinstance(comments, list) else []
	# Stable sort: comments with equal timestamps keep their API order.
	thread.sort(key=lambda comment: str(comment.get("created_at") or ""))
	answer_index = None
	for index, comment in enumerate(thread):
		if ANSWER_COMMAND_RE.match(_comment_body(comment)):
			answer_index = index
	if answer_index is None:
		return done("no_answer")
	answer = thread[answer_index]
	if not _comment_trusted(answer, pipeline_login):
		return done("untrusted_answer")
	questions_text = ""
	for comment in reversed(thread[:answer_index]):
		body = _comment_body(comment)
		if CLARIFICATION_QUESTIONS_MARKER in body and _comment_trusted(comment, pipeline_login):
			questions_text = body
			break
	if not questions_text:
		return done("no_questions")
	try:
		# Sibling import from this file's own (trusted support) directory,
		# loaded here so `classify` never depends on it.
		import auto_decisions  # noqa: PLC0415
	except ImportError:
		return done("parser_missing")
	answer_body = _comment_body(answer)
	auto = bool(AUTO_ANSWER_TOKEN_RE.match(answer_body))
	result["answer_source"] = "auto" if auto else "human"
	pick = _answer_pick(questions_text, _answer_text(answer_body), qid, auto_decisions)
	if pick != letter:
		return done("pick_mismatch")
	questions, _order = auto_decisions._question_blocks(questions_text)
	question = questions.get(qid)
	option = None
	if question:
		option = next((item for item in question["options"] if item.get("letter") == letter), None)
	if option is None:
		return done("option_missing")
	if auto and not option.get("recommended"):
		return done("auto_not_recommended")
	option_text = str(option.get("text") or "")
	if isinstance(context, dict):
		context.update({"answer": answer, "answer_body": answer_body, "qid": qid, "letter": letter,
			"question": question, "option_text": option_text, "questions_text": questions_text, "auto": auto})
	if (not NO_WORK_RE.search(option_text) or NO_WORK_NEGATED_RE.search(option_text)
		or NO_WORK_QUALIFIED_RE.search(option_text) or NO_WORK_ASKS_FOR_WORK_RE.search(option_text)):
		# Issue #12543: on a workflow-heal issue only, a "build nothing" option
		# whose work word sits in a descriptive sentence, with a rationale that
		# says no code change, closes as not planned. Anything else keeps the
		# refusal (and heal-refile or the blocked path after it).
		if not _heal_no_work_close_allowed(meta, labels, option_text, questions_text, answer_body, qid):
			return done("option_not_no_work")
	answer_id = answer.get("id")
	if isinstance(answer_id, bool) or not isinstance(answer_id, int) or answer_id <= 0:
		# The workflow re-checks this id against a fresh read before closing.
		return done("answer_id_missing")
	result["answer_id"] = str(answer_id)
	# An edited answer keeps its id; the workflow also compares this digest.
	result["answer_digest"] = hashlib.sha256(answer_body.encode("utf-8")).hexdigest()
	result["question_text"] = _safe_text(question.get("question") or "", 300)
	result["option_text"] = _safe_text(option_text, 300)
	url = answer.get("html_url")
	if isinstance(url, str) and REPO_RE.fullmatch(repo or "") and re.fullmatch(
		r"https://github\.com/" + re.escape(repo) + r"/issues/[0-9]{1,10}#issuecomment-[0-9]{1,20}", url, re.IGNORECASE
	):
		result["answer_url"] = url
	result["outcome"] = "not_planned"
	result["reason"] = ""
	result["comment_body"] = render_not_planned_comment(result)
	return result


def _main_not_planned(args: argparse.Namespace) -> int:
	try:
		with open(args.output_file, encoding="utf-8", errors="replace") as handle:
			output_text = handle.read()
	except OSError:
		output_text = ""
	try:
		with open(args.comments_file, encoding="utf-8", errors="replace") as handle:
			comments = _comments_from_text(handle.read())
	except (OSError, ValueError):
		comments = []
	try:
		with open(args.issue_meta_file, encoding="utf-8") as handle:
			meta = json.load(handle)
	except (OSError, ValueError):
		meta = None
	result = not_planned_decision(output_text, comments, meta, args.pipeline_login, args.repo)
	with open(args.out, "w", encoding="utf-8") as handle:
		json.dump(result, handle)
		handle.write("\n")
	print(
		"PLAN_SUPERSEDED_MERGED_PR not-planned outcome={} reason={} question={} option={} source={}".format(
			result["outcome"], result["reason"] or "-", result["question"] or "-", result["option"] or "-",
			result["answer_source"] or "-"),
		file=sys.stderr,
	)
	return 0


# ---------------------------------------------------------------------------
# Issue #11636: a workflow-heal issue whose answered decision is "build nothing
# here, close as not planned and re-file the fix" names files outside its heal
# scope. not_planned_decision refuses that option (option_not_no_work, it asks
# for work); this re-files the work as a normal issue instead, only when the
# decision says the fix belongs outside this issue (#12543: skip reasons
# `decision_no_work` and `no_refile_statement`). No API calls:
# plan.yml's "Re-file heal decision outside heal scope" step does the reads
# and writes.
HEAL_REFILE_MARKER_PREFIX = "<!-- ai:heal-refile:v1"
HEAL_LABEL = "ai:workflow-heal"
HEAL_REFILE_ENGINE_LABELS = ("ai:engine-claude", "ai:codex")
# One cap for every decision-named path list (the decision grant's).
HEAL_REFILE_MAX_PATHS = ftsg.DECISION_SCOPE_GRANT_MAX_PATHS
HEAL_REFILE_DIAGNOSIS_LIMIT = 6000
HEAL_REFILE_COMPANION_PATHS = ("tests/**", "changelog.d/*", "agents.d/*")
HEAL_REFILE_MANAGED_LABEL = "ai:orchestrator-managed"
HEAL_REFILE_ROUTING_LINE_RE = re.compile(r"^-\s*\*\*(?:Tracking issue|Integration branch):\*\*", re.MULTILINE)
HEAL_REFILE_SOURCE_RE = re.compile(
	r"<!--\s*workflow-failure-heal:source=([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]{0,9})\s*-->")
HEAL_REFILE_HEADING_RE = re.compile(r"^## Automated workflow failure heal\b.*$", re.MULTILINE)
# The heal lineage root (later generations keep it), else the fingerprint.
HEAL_REFILE_ROOT_RE = re.compile(r"<!--\s*workflow-failure-heal:root=([0-9a-f]{64})\s*-->")
HEAL_REFILE_FP_RE = re.compile(r"<!--\s*workflow-failure-heal:fp=([0-9a-f]{64})\s*-->")
HEAL_REFILE_ROOT_MARKER_PREFIX = "<!-- ai:heal-refile-root:v1"
_HEAL_REFILE_FENCE_RE = re.compile(r"^\s*(?:```|~~~)", re.MULTILINE)
# A `#<digit>` in copied text gets a word joiner after `#` so it never reads
# as an issue reference (an origin-chain source or a closing keyword target).
_HEAL_REFILE_ISSUE_REF_RE = re.compile(r"#(?=[0-9])")


def _heal_refile_neutral(text: str) -> str:
	return _HEAL_REFILE_ISSUE_REF_RE.sub("#\u2060", text)


def heal_refile_diagnosis(body: str) -> str:
	"""The heal body's diagnosis region, comment-free, capped and blockquoted.

	The region is the text between the first `---` rule after the
	`## Automated workflow failure heal` heading and the next rule; a rule
	inside a fenced block (log evidence) does not count. Every line
	is prefixed with `> `, so copied text cannot start a files_touched block,
	an origin footer line or a pipeline marker in the new issue.
	"""
	text = ""
	heading = HEAL_REFILE_HEADING_RE.search(body or "")
	if heading:
		rules = [rule for rule in HEADER_RULE_RE.finditer(body, heading.end())
			if len(_HEAL_REFILE_FENCE_RE.findall(body, heading.end(), rule.start())) % 2 == 0]
		if rules:
			text = body[rules[0].end(): rules[1].start() if len(rules) > 1 else len(body)]
	text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
	text = text.replace("<!--", "").replace("-->", "")
	text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
	text = text.strip()[:HEAL_REFILE_DIAGNOSIS_LIMIT].strip()
	if not text:
		text = "_(no diagnosis found in the heal issue body)_"
	text = _heal_refile_neutral(text)
	return "\n".join(("> " + line).rstrip() for line in text.splitlines())


def _heal_refile_source_ref(body: str, repo: str) -> str:
	match = HEAL_REFILE_SOURCE_RE.search(body or "")
	if not match or not REPO_RE.fullmatch(repo or ""):
		return ""
	if match.group(1).lower() == repo.lower():
		return f"#{match.group(2)}"
	return f"{match.group(1)}#{match.group(2)}"


def _heal_refile_root(body: str) -> str:
	# Only the leading marker header (before the heal heading), so a marker
	# copied into the diagnosis or log evidence never picks the lineage key.
	heading = HEAL_REFILE_HEADING_RE.search(body or "")
	header = body[: heading.start()] if heading else ""
	match = HEAL_REFILE_ROOT_RE.search(header) or HEAL_REFILE_FP_RE.search(header)
	return match.group(1) if match else ""


def render_heal_refile_body(heal_issue: int, paths: list[str], decisions: list[dict], diagnosis: str,
	source_ref: str, root: str = "") -> str:
	"""Body of the re-filed issue; the files_touched block comes first, the marker last."""
	lines = [
		f"## Re-filed from workflow heal #{heal_issue}",
		"",
		f"The answered clarification decision on workflow heal issue #{heal_issue} puts the fix in files outside "
		"that issue's heal scope. The pipeline re-filed the work here as a normal issue and closed the heal issue "
		"as not planned. The answered decisions below define what fixed means.",
		"",
		"files_touched:",
	]
	lines += [f"  - {path}" for path in list(paths) + list(HEAL_REFILE_COMPANION_PATHS)]
	lines += ["", "## Definition of fixed (answered decisions)", ""]
	for decision in decisions:
		qid = _safe_text(decision.get("qid") or "", 8)
		pick = _safe_text(decision.get("pick") or "", 16)
		picked = "; ".join(_safe_text(item.get("text") or "", 300) for item in decision.get("picked") or []
			if isinstance(item, dict))
		line = f"- **{qid}**: {_safe_text(decision.get('question') or '', 300)} Answer: **{pick}**"
		if picked:
			line += f" ({picked})"
		why = _safe_text(decision.get("why") or "", 600)
		if why:
			line += f". Rationale: {why}"
		lines.append(_heal_refile_neutral(line))
	if not decisions:
		lines.append("- (no parsed decisions)")
	lines += ["", f"## Diagnosis (from #{heal_issue})", "", diagnosis, ""]
	lines.append(f"Refs #{heal_issue}")
	if source_ref:
		lines.append(f"Refs {source_ref}")
	lines += [
		"",
		"---",
		"",
		f"- Source issue: #{heal_issue}",
		"",
	]
	if root:
		# A later heal generation of the same failure finds this open re-file.
		lines.append(f"{HEAL_REFILE_ROOT_MARKER_PREFIX} root={root} -->")
	lines += [
		f"{HEAL_REFILE_MARKER_PREFIX} source={heal_issue} -->",
	]
	return "\n".join(lines)


def heal_refile_decision(output_text: str, comments: object, meta: object, pipeline_login: str, repo: str = "") -> dict:
	"""Decide whether a blocked heal issue's answered decision re-files its fix as a new issue."""
	result: dict = {"outcome": "skip", "reason": "", "heal_issue": None, "question": "", "option": "",
		"answer_source": "", "answer_id": "", "answer_digest": "", "paths": [], "labels": [], "source_ref": "",
		"title": "", "body": "", "marker": "", "root": ""}

	def skip(reason: str) -> dict:
		result["outcome"] = "skip"
		result["reason"] = reason
		return result

	context: dict = {}
	np_result = not_planned_decision(output_text, comments, meta, pipeline_login, repo, context=context)
	if np_result.get("reason") != "option_not_no_work" or not context:
		np_reason = str(np_result.get("reason") or np_result.get("outcome") or "")
		return skip(re.sub(r"[^a-z_:]", "", "not_refile_shape:" + np_reason)[:80])
	labels = _labels(meta)
	if HEAL_LABEL not in labels:
		return skip("not_heal_issue")
	body = _body(meta)
	if HEAL_REFILE_MANAGED_LABEL in labels or HEAL_REFILE_ROUTING_LINE_RE.search(body):
		# A normal re-filed issue targets the default branch; a wave or
		# integration-branch heal would lose its routing (#11636 D6).
		return skip("integration_heal")
	option_text = context["option_text"]
	if not NO_WORK_RE.search(option_text) or NO_WORK_NEGATED_RE.search(option_text):
		return skip("option_not_close")
	number = meta.get("number")
	if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
		return skip("issue_number_missing")
	import auto_decisions  # noqa: PLC0415  (loaded by not_planned_decision already)
	parsed = auto_decisions.from_answers(context["questions_text"], _answer_text(context["answer_body"]))
	decisions = [item for item in parsed.get("decisions", []) if isinstance(item, dict)]
	rationale = _decision_rationale(context["questions_text"], context["answer_body"], context["qid"])
	question = context.get("question") if isinstance(context.get("question"), dict) else {}
	question_text = str(question.get("question") or "")
	# Issue #12543: a plain no-work rationale with no re-file wording in the
	# option is a no-work decision, never new work; and a re-file needs the
	# decision to say the fix belongs outside this issue.
	# Only the answer's own rationale entry counts here (never the picked-option
	# fallback), and re-file or outside-the-heal-scope wording wins over it.
	if (_rationale_says_no_work(_decision_explicit_rationale(context["answer_body"], context["qid"]))
		and not _has_refile_statement(question_text, option_text, rationale)):
		return skip("decision_no_work")
	if not _has_refile_statement(question_text, option_text, rationale):
		return skip("no_refile_statement")
	paths = _heal_refile_scope_paths([rationale, option_text])
	if not paths:
		return skip("no_paths")
	if len(paths) > HEAL_REFILE_MAX_PATHS:
		return skip("too_many_paths")
	answer = context["answer"]
	answer_id = answer.get("id")
	if isinstance(answer_id, bool) or not isinstance(answer_id, int) or answer_id <= 0:
		return skip("answer_id_missing")
	source_ref = _heal_refile_source_ref(body, repo)
	root = _heal_refile_root(body)
	title = _safe_text(meta.get("title") or "", 200)
	result.update({
		"heal_issue": number,
		"question": context["qid"],
		"option": context["letter"],
		"answer_source": "auto" if context["auto"] else "human",
		"answer_id": str(answer_id),
		"answer_digest": hashlib.sha256(context["answer_body"].encode("utf-8")).hexdigest(),
		"paths": paths,
		"labels": [label for label in HEAL_REFILE_ENGINE_LABELS if label in labels][:1],
		"source_ref": source_ref,
		"root": root,
		"title": f"Re-file of workflow heal #{number}: {title}".rstrip(": ").rstrip(),
		"body": render_heal_refile_body(number, paths, decisions, heal_refile_diagnosis(body), source_ref, root),
		"marker": f"{HEAL_REFILE_MARKER_PREFIX} source={number} -->",
	})
	result["outcome"] = "refile"
	result["reason"] = ""
	return result


def _main_heal_refile(args: argparse.Namespace) -> int:
	try:
		with open(args.output_file, encoding="utf-8", errors="replace") as handle:
			output_text = handle.read()
	except OSError:
		output_text = ""
	try:
		with open(args.comments_file, encoding="utf-8", errors="replace") as handle:
			comments = _comments_from_text(handle.read())
	except (OSError, ValueError):
		comments = []
	try:
		with open(args.issue_meta_file, encoding="utf-8") as handle:
			meta = json.load(handle)
	except (OSError, ValueError):
		meta = None
	result = heal_refile_decision(output_text, comments, meta, args.pipeline_login, args.repo)
	with open(args.out, "w", encoding="utf-8") as handle:
		json.dump(result, handle)
		handle.write("\n")
	print(
		"PLAN_SUPERSEDED_MERGED_PR heal-refile outcome={} reason={} paths={}".format(
			result["outcome"], result["reason"] or "-", len(result["paths"])),
		file=sys.stderr,
	)
	return 0


# ---------------------------------------------------------------------------
# Issue #12597: a workflow-heal plan held as `heal_scope_plan_out_of_scope`
# (the plan needs files outside the heal scope) parked the heal issue until a
# maintainer re-filed it by hand. This re-files the held plan as a normal
# issue. The re-file carries a files_touched block of non-automation companion
# paths only (never no block: a pipeline-authored issue without one gets the
# open automation grant, and plan auto-approval would approve the very plan
# the heal scope held), so its plan is held again until a maintainer grants
# exact paths. No API calls: plan.yml's "Re-file out-of-scope heal plan" step
# does the reads and writes.
HEAL_SCOPE_REFILE_MARKER_PREFIX = "<!-- ai:heal-scope-refile:v1"
HEAL_SCOPE_REFILE_ROOT_MARKER_PREFIX = "<!-- ai:heal-scope-refile-root:v1"
# The close-failure note carries this line (before its `new=M` marker) when #M
# is an earlier heal generation's open re-file, so a rerun keeps that wording.
HEAL_SCOPE_REFILE_ROOT_REUSED_PREFIX = "<!-- ai:heal-scope-refile-root-reused:v1"
# Last line of the comment that copies this heal issue's held plan onto a
# reused earlier-generation re-file.
HEAL_SCOPE_REFILE_PLAN_COPY_PREFIX = "<!-- ai:heal-scope-refile-plan:v1"
HEAL_SCOPE_REFILE_PLAN_LIMIT = 20000
HEAL_SCOPE_REFILE_MAX_PATHS = 50
HEAL_SCOPE_HOLD_MARKER_RE = re.compile(
	r"<!-- ai:automation-path-plan-hold:v1 issue=([0-9]+) reason=heal_scope_plan_out_of_scope source=plan "
	r"paths=([A-Za-z0-9+/=]*) -->")
# The close-failure note the plan.yml step posts; any other marker comment
# explains the close.
HEAL_SCOPE_REFILE_CLOSE_FAILED_PREFIX = "Re-filed as #{new}, but closing this heal issue failed"
_HEAL_SCOPE_MENTION_RE = re.compile(r"@(?=[A-Za-z0-9_-])")
_HEAL_SCOPE_PATH_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._/*?\[\]-]")


def heal_scope_refile_plan_quote(plan_text: object, plan_comment_id: str = "") -> str:
	"""The held plan as comment-free, capped, neutralized blockquote text.

	Every line starts with `> `, so copied text can never start a
	files_touched block, an origin footer line or a pipeline marker; `#<digit>`
	and `@name` get a word joiner so the copy references and mentions nothing.
	"""
	text = plan_text if isinstance(plan_text, str) else ""
	text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
	text = text.replace("<!--", "").replace("-->", "")
	text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
	text = text.strip()
	truncated = False
	if len(text) > HEAL_SCOPE_REFILE_PLAN_LIMIT:
		cut = text.rfind("\n", 0, HEAL_SCOPE_REFILE_PLAN_LIMIT + 1)
		text = text[: cut if cut > 0 else HEAL_SCOPE_REFILE_PLAN_LIMIT].rstrip()
		truncated = True
	if not text:
		text = "_(the held plan text was empty)_"
	text = _HEAL_SCOPE_MENTION_RE.sub("@\u2060", _heal_refile_neutral(text))
	quoted = "\n".join(("> " + line).rstrip() for line in text.splitlines())
	if truncated:
		comment_id = plan_comment_id if isinstance(plan_comment_id, str) and plan_comment_id.isdigit() else "unknown"
		quoted += (f"\n>\n> _(plan truncated at a line end below {HEAL_SCOPE_REFILE_PLAN_LIMIT} characters; "
			f"the full plan is plan comment {comment_id} on the heal issue)_")
	return quoted


def render_heal_scope_refile_body(heal_issue: int, plan_comment_id: str, plan_quote: str, paths: list[str],
	diagnosis: str, source_ref: str, root: str = "") -> str:
	"""Body of the re-filed issue; the companion-only files_touched block comes first, the marker last."""
	lines = [
		f"## Re-filed from workflow heal #{heal_issue} (plan outside the heal scope)",
		"",
		f"The plan for workflow heal issue #{heal_issue} changes files outside that issue's heal scope, so automatic "
		"approval was withheld (`heal_scope_plan_out_of_scope`) and implementation could not commit it. The pipeline "
		"re-filed the held plan here as a normal issue and closed the heal issue as not planned.",
		"",
		"files_touched:",
	]
	lines += [f"  - {path}" for path in HEAL_REFILE_COMPANION_PATHS]
	lines += [
		"",
		"## What a maintainer does",
		"",
		"The `files_touched` list above grants no automation path, so the plan for this issue is held again. "
		"Review the plan, add the exact files it needs to that list, then reply `/approved` on this issue's plan. "
		"Set the repository variable `HEAL_SCOPE_REFILE_ENABLED` to `false` to turn this re-file off.",
		"",
		"## Plan files outside the heal scope",
		"",
	]
	safe = [_HEAL_SCOPE_PATH_UNSAFE_RE.sub("", path) for path in paths if isinstance(path, str)]
	safe = [path for path in safe if path]
	if safe:
		lines += [f"- `{path}`" for path in safe[:HEAL_SCOPE_REFILE_MAX_PATHS]]
		if len(safe) > HEAL_SCOPE_REFILE_MAX_PATHS:
			lines.append(f"- ... and {len(safe) - HEAL_SCOPE_REFILE_MAX_PATHS} more")
	else:
		lines.append("_(unavailable)_")
	lines += [
		"",
		f"## Held plan (model-written, untrusted; from #{heal_issue})",
		"",
		plan_quote,
		"",
		f"## Diagnosis (from #{heal_issue})",
		"",
		diagnosis,
		"",
		f"Refs #{heal_issue}",
	]
	if source_ref:
		lines.append(f"Refs {source_ref}")
	lines += ["", "---", "", f"- Source issue: #{heal_issue}", ""]
	if root:
		# A later heal generation of the same failure finds this open re-file.
		lines.append(f"{HEAL_SCOPE_REFILE_ROOT_MARKER_PREFIX} root={root} -->")
	lines.append(f"{HEAL_SCOPE_REFILE_MARKER_PREFIX} heal={heal_issue} plan_comment={plan_comment_id} -->")
	return "\n".join(lines)


def render_heal_scope_refile_root_comment(heal_issue: int, plan_comment_id: str, plan_quote: str) -> str:
	"""Comment that copies this heal issue's held plan onto a reused earlier-generation re-file."""
	return "\n".join([
		f"## Held plan from a later heal generation (model-written, untrusted; from #{heal_issue})",
		"",
		(f"Workflow heal #{heal_issue} is a later heal generation of the same failure. Its plan was also held as "
			"outside the heal scope, and every out-of-scope file it names is already listed on this issue, so the "
			"pipeline added that plan here instead of filing another issue."),
		"",
		plan_quote,
		"",
		f"{HEAL_SCOPE_REFILE_PLAN_COPY_PREFIX} heal={heal_issue} plan_comment={plan_comment_id} -->",
	])


def _heal_scope_hold_paths(comments: list[dict], heal_issue: int, pipeline_login: str) -> list[str]:
	"""Paths of the newest trusted `heal_scope_plan_out_of_scope` hold marker for this issue ([] when none)."""
	thread = sorted((comment for comment in comments if isinstance(comment, dict)),
		key=lambda comment: str(comment.get("created_at") or ""))
	for comment in reversed(thread):
		user = comment.get("user")
		login = user.get("login") if isinstance(user, dict) else ""
		# The hold's own duplicate check trusts a `[bot]` login or a trusted association.
		trusted = (isinstance(login, str) and login.endswith("[bot]")) or _comment_trusted(comment, pipeline_login)
		if not trusted:
			continue
		match = None
		for candidate in HEAL_SCOPE_HOLD_MARKER_RE.finditer(_comment_body(comment)):
			if int(candidate.group(1)) == heal_issue:
				match = candidate
		if match is None:
			continue
		try:
			decoded = json.loads(base64.b64decode(match.group(2), validate=True).decode("utf-8"))
		except (ValueError, UnicodeDecodeError):
			return []
		if not isinstance(decoded, list):
			return []
		return [path for path in decoded if isinstance(path, str) and path][:200]
	return []


def heal_scope_refile_decision(meta: object, comments: object, plan_text: object, plan_comment_id: object,
	pipeline_login: str, repo: str = "") -> dict:
	"""Decide whether a heal plan held as out of the heal scope is re-filed as a normal issue."""
	result: dict = {"outcome": "skip", "reason": "", "heal_issue": None, "new_issue": "", "existing": "",
		"paths": [], "labels": [], "source_ref": "", "root": "", "title": "", "body": "", "marker": "",
		"search_key": "", "root_reused": "", "root_comment": ""}

	def skip(reason: str) -> dict:
		result["outcome"] = "skip"
		result["reason"] = reason
		return result

	if not isinstance(meta, dict):
		return skip("issue_meta_invalid")
	number = meta.get("number")
	if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
		return skip("issue_meta_invalid")
	labels = _labels(meta)
	if HEAL_LABEL not in labels:
		return skip("not_heal_issue")
	body = _body(meta)
	if HEAL_REFILE_MANAGED_LABEL in labels or HEAL_REFILE_ROUTING_LINE_RE.search(body):
		# A normal re-filed issue targets the default branch; a wave or
		# integration-branch heal would lose its routing (#11636 D6).
		return skip("integration_heal")
	if not isinstance(pipeline_login, str) or not ftsg.LOGIN_RE.fullmatch(pipeline_login):
		return skip("identity_unavailable")
	comment_id = plan_comment_id if isinstance(plan_comment_id, str) else ""
	if not re.fullmatch(r"[1-9][0-9]{0,19}", comment_id):
		return skip("plan_comment_missing")
	if not isinstance(plan_text, str) or not plan_text.strip():
		return skip("plan_text_missing")
	result["heal_issue"] = number
	thread = [comment for comment in comments if isinstance(comment, dict)] if isinstance(comments, list) else []
	thread.sort(key=lambda comment: str(comment.get("created_at") or ""))
	# At most one re-file per heal issue (D3): a pipeline-login comment whose
	# last line is the exact `new=M` marker names it. Only the close-failure
	# note means the explanation comment is still owed.
	marker_re = re.compile(re.escape(HEAL_SCOPE_REFILE_MARKER_PREFIX) + r" heal=" + str(number)
		+ r" new=([1-9][0-9]{0,9}) -->")
	found, explained, root_reused = "", set(), set()
	for comment in thread:
		user = comment.get("user")
		if not isinstance(user, dict) or user.get("login") != pipeline_login:
			continue
		text = _comment_body(comment).strip()
		lines = text.splitlines()
		match = marker_re.fullmatch(lines[-1].strip()) if lines else None
		if not match or match.group(1) == str(number):
			continue
		found = match.group(1)
		if not text.startswith(HEAL_SCOPE_REFILE_CLOSE_FAILED_PREFIX.format(new=found)):
			explained.add(found)
		elif f"{HEAL_SCOPE_REFILE_ROOT_REUSED_PREFIX} new={found} -->" in (line.strip() for line in lines):
			root_reused.add(found)
	if found:
		result.update({"outcome": "exists", "reason": "", "new_issue": found,
			"existing": "explained" if found in explained else "close_failed",
			"root_reused": "true" if found in root_reused and found not in explained else ""})
		return result
	paths = _heal_scope_hold_paths(thread, number, pipeline_login)
	source_ref = _heal_refile_source_ref(body, repo)
	root = _heal_refile_root(body)
	title = _safe_text(meta.get("title") or "", 200)
	quote = heal_scope_refile_plan_quote(plan_text, comment_id)
	result.update({
		"paths": paths,
		"labels": [label for label in HEAL_REFILE_ENGINE_LABELS if label in labels][:1],
		"source_ref": source_ref,
		"root": root,
		"title": f"Re-file of out-of-scope heal plan #{number}: {title}".rstrip(": ").rstrip(),
		"body": render_heal_scope_refile_body(number, comment_id, quote, paths, heal_refile_diagnosis(body),
			source_ref, root),
		"marker": f"{HEAL_SCOPE_REFILE_MARKER_PREFIX} heal={number} plan_comment={comment_id} -->",
		"search_key": f"ai:heal-scope-refile:v1 heal={number}",
		"root_comment": render_heal_scope_refile_root_comment(number, comment_id, quote),
	})
	result["outcome"] = "refile"
	result["reason"] = ""
	return result


def _main_heal_scope_refile(args: argparse.Namespace) -> int:
	try:
		with open(args.issue_meta_file, encoding="utf-8") as handle:
			meta = json.load(handle)
		with open(args.comments_file, encoding="utf-8", errors="replace") as handle:
			comments = _comments_from_text(handle.read())
		with open(args.plan_file, encoding="utf-8", errors="replace") as handle:
			plan_text = handle.read()
	except (OSError, ValueError) as exc:
		print(f"PLAN_SUPERSEDED_MERGED_PR heal-scope-refile error=unreadable_input ({type(exc).__name__})",
			file=sys.stderr)
		return 1
	result = heal_scope_refile_decision(meta, comments, plan_text, args.plan_comment_id, args.pipeline_login,
		args.repo)
	with open(args.out, "w", encoding="utf-8") as handle:
		json.dump(result, handle)
		handle.write("\n")
	print(
		"PLAN_SUPERSEDED_MERGED_PR heal-scope-refile outcome={} reason={} paths={}".format(
			result["outcome"], result["reason"] or "-", len(result["paths"])),
		file=sys.stderr,
	)
	return 0


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)
	cmd = sub.add_parser("classify")
	cmd.add_argument("--issue-meta-file", required=True)
	cmd.add_argument("--repo", required=True)
	cmd.add_argument("--pipeline-login", default="")
	cmd.add_argument("--out", required=True)
	not_planned_cmd = sub.add_parser("not-planned")
	not_planned_cmd.add_argument("--output-file", required=True)
	not_planned_cmd.add_argument("--comments-file", required=True)
	not_planned_cmd.add_argument("--issue-meta-file", required=True)
	not_planned_cmd.add_argument("--repo", required=True)
	not_planned_cmd.add_argument("--pipeline-login", default="")
	not_planned_cmd.add_argument("--out", required=True)
	heal_refile_cmd = sub.add_parser("heal-refile")
	heal_refile_cmd.add_argument("--output-file", required=True)
	heal_refile_cmd.add_argument("--comments-file", required=True)
	heal_refile_cmd.add_argument("--issue-meta-file", required=True)
	heal_refile_cmd.add_argument("--repo", required=True)
	heal_refile_cmd.add_argument("--pipeline-login", default="")
	heal_refile_cmd.add_argument("--out", required=True)
	heal_scope_refile_cmd = sub.add_parser("heal-scope-refile")
	heal_scope_refile_cmd.add_argument("--issue-meta-file", required=True)
	heal_scope_refile_cmd.add_argument("--comments-file", required=True)
	heal_scope_refile_cmd.add_argument("--plan-file", required=True)
	heal_scope_refile_cmd.add_argument("--plan-comment-id", default="")
	heal_scope_refile_cmd.add_argument("--repo", required=True)
	heal_scope_refile_cmd.add_argument("--pipeline-login", default="")
	heal_scope_refile_cmd.add_argument("--out", required=True)
	args = parser.parse_args(argv)
	if not REPO_RE.fullmatch(args.repo):
		print("PLAN_SUPERSEDED_MERGED_PR error=invalid_repo", file=sys.stderr)
		return 2
	if args.command == "not-planned":
		return _main_not_planned(args)
	if args.command == "heal-refile":
		return _main_heal_refile(args)
	if args.command == "heal-scope-refile":
		return _main_heal_scope_refile(args)
	try:
		with open(args.issue_meta_file, encoding="utf-8") as handle:
			meta = json.load(handle)
	except (OSError, ValueError):
		meta = None
	result = classify(meta, args.repo, args.pipeline_login)
	with open(args.out, "w", encoding="utf-8") as handle:
		json.dump(result, handle)
		handle.write("\n")
	print(
		"PLAN_SUPERSEDED_MERGED_PR classify outcome={} reason={} source={} pr={} check={} api_calls={}".format(
			result["outcome"], result["reason"] or "-", result["source_issue"] or "-", result["pr"] or "-",
			_safe_text(result["check_name"]) or "-", result["api_calls"]),
		file=sys.stderr,
	)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
