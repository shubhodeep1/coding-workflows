#!/usr/bin/env python3
"""Turn an unblock verdict into the GitHub operations that carry it out.

The unblock judge (scripts/unblock_judge.sh,
docs/plans/replace-claude-sessions-with-cli-engine-plan.md Phase 7) asks this
script what to do, then runs the operations in order. Every decision about
which existing command resumes which stop lives here, so it is tested without
the network; the shell only executes.

  plan --verdict-file PATH --context-file PATH
      PATH of --verdict-file is `unblock_ledger.py validate` output. The
      context is `{"repo", "kind", "item", "stop", "labels", "tracking",
       "has_plan", "linked_issue", "title", "security_finding_id", "security_source_body",
       "pr_trusted", "pr_author",
       "pr_head_repo", "pr_head_sha"}` (`tracking` is the project's
       tracking issue number for a project item or a child issue, else null;
       `has_plan` is true when the issue already has an implementation plan;
       `security_finding_id` is optional and validated before reuse).
       PR provenance is validated again here; missing or malformed fields fail
       closed for issue-creating PR verdicts. Optional `source_issue_body` /
       `source_issue_labels` (a trusted PR's single linked issue, sent only by
       the conflict resolver's host-only re-issue, issue #6748; the unblock
       judge never sends them) carry that issue's security finding marker,
       `Integration branch` and `Depends on` lines onto a PR re-issue; optional
       `pr_base_branch` (same caller) is the Integration branch when the
       linked issue declares none. The host-only re-issue (stop
       `conflict-host-only`, #11436) also sends the PR's `pr_head_ref`, an
       optional `source_plan_comment_id` (the linked issue's approved plan
       comment id, a positive integer or null) and
       `source_issue_author_trusted` (true only when the linked issue's author
       is an OWNER/MEMBER/COLLABORATOR); its re-issue body then gains a
       `## Source` section (original issue, approved plan link, source branch
       and the marker `<!-- ai:reissue-source:v1 pr=<n> issue=<n|none>
       branch=<ref|none> sha=<sha> plan_comment=<id|none> -->`) and, for a
       trusted author, the linked issue's body quoted under
       `## Original specification` (capped at 20,000 characters, cut at a
       line end, markers and @mentions neutralised, every line `>`-quoted).
       It may also send `review_followups` (`[{number, author, body}]`, the
       closed PR's open review follow-ups, #12568) and
       `review_followups_login` (the pipeline login); entries by that login
       with an exact `AI_REVIEW_UNREACHABLE_ROUTE pr=<item> route=pr_branch`
       or `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<item>` marker line are quoted,
       neutralised the same way, under
       `## Open review findings of the closed pull request` before the spec
       (at most 30,000 characters; a finding that does not fit is named with
       its link). Finding paths are labelled inside or outside the original
       issue's files_touched grant; no grant is written. Each entry also
       carries `review_comments` (`[{author, body}]`, the later review
       rounds' comments on the follow-up) and `review_comments_complete`
       (true only when they were read). A follow-up whose findings, comments
       included, were all quoted gets `<!-- ai:reissue-followup:v1 pr=<item>
       issue=<n> -->`, which the conflict resolver reads to retire it.
       `review_followups_omitted` lists matching follow-ups past the cap;
       they are named, never marked.
       Optional `pr_head_ref` (the trusted
       PR's same-repository head ref, sent by the unblock judge, #9938): a
       standalone `descope` / `operator_step` fix-up for a PR whose head is
       `ai/issue-<n>` carries `- Integration branch: <head>` so it is
       planned on the PR head. Optional `pr_state` (`open` | `closed`),
       `pr_default_branch` and `pr_head_protected` (bool) (#10383, trusted PR
       only, from the judge's pulls read and one branches read): with them
       and UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED on (unset, empty or `true`;
       `false` off; any other value off with a warning) any open
       same-repository head gets the line except the default branch, `stable`,
       `promote-candidate`, `orchestrator/project-<n>` and a protected branch
       (fixup_head_route). A refused head files no fix-up: with the
       needs-human digest on, `plan` parks the PR (`needs_human`, reason
       `fixup_head_unroutable`). Without the facts the `ai/issue-<n>` rule
       holds; a validated head that is not `ai/issue-<n>` is then refused
       (`head_unverified_unroutable`, so the PR is parked the same way) while
       UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED is on (unset, empty or
       `true`; `false` files the line-less fix-up as before, #11921). In this repository (SOURCE_REPO) a `descope` / `operator_step`
       fix-up for a project's tracking issue or its trusted final PR (head
       `orchestrator/project-<n>`) whose instructions name only runtime paths
       (`scripts/`, `.github/workflows/`, `prompts/`) is filed standalone with
       no `Integration branch` line and a wait on the item, so it lands on the
       default branch the poller runs from; it logs
       `UNBLOCK_FIXUP_TARGET item=<n> fixup=unblock-<n>-r<r> target=main
       reason=self_hosted_runtime` (#10973). Trusted PR-derived issue bodies
       carry an audit-only `ai:unblock-provenance:v1` marker.
       `accept_with_followup` on an `ai:security` issue is refused here too: it
       yields only a keep-open comment and a WARNING, never a follow-up issue
       or a resume command, so the finding stays blocked (#6541).
       Optional `project_integration_branch`, `project_status` and
       `project_final_merge_status` (unblock_judge.sh, from the pipeline
       login's project state for a project item or a child issue / PR, #11795):
       an `accept_with_followup` follow-up for an item of a live project
       carries ``- Integration branch: `orchestrator/project-<tracking>` `` so
       planning reads the project's branch (_followup_integration_branch). The
       line is added only when the state's branch equals that name (or a
       trusted PR's `project_pr_base_branch` / `pr_base_branch` does, or a
       child issue's own `Integration branch:` line sent as
       `project_item_body` does) and the project is not `complete`,
       `abandoned` or `final_merge_status` `merged` / `superseded-by-main`,
       and its branch is not recorded as deleted (`final_merge_status`
       `failed` with the poller's missing-branch `project_final_merge_error`,
       reason `branch_missing`); it logs
       `UNBLOCK_FOLLOWUP_BRANCH item=<n> tracking=<t> outcome=routed|omitted
       reason=<token>`. Malformed values are dropped (no line). A standalone
       item's follow-up is unchanged.
       Optional `chain_title` (unblock_judge.sh, a trusted PR only): the title
       of the issue the PR implements (its `ai/issue-<n>` head branch). It
       carries the chain prefixes a PR title does not have; see "Chain
       lineage in titles" below.
       Optional `protected_rejection` (`{"guard": "automation-path", "run",
       "paths", "truncated"}`, issues only; the judge sets it only with
       UNBLOCK_PROTECTED_HANDOFF_ENABLED=true, #7060): the newest trusted
       guard comment on the issue is an automation-path grant rejection, so a
       fix-up would hit the same guard. `descope` and `operator_step` then
       record an operator handoff (an operator step, then a comment ending in
       the hold marker
       `<!-- ai:unblock-wait:v1 item=<n> reason=operator_handoff run=<r> -->`,
       then a WARNING) and create no fix-up; the issue stays blocked. A malformed value is dropped and the normal path runs.
      An optional `ci_owner` object `{"number", "state", "head_sha",
      "head_ref", "base_ref"}` carries the facts scripts/unblock_judge.sh read
      about the pull request that owns a CI-failure issue (#7032). `state` is
      `superseded` (merged into the default or declared integration branch
      with its required checks green: the `reissue` verdict closes the issue
      as not planned instead of re-issuing it), `open` (the re-issue carries
      the triage PR marker and a standalone `- Integration branch:` line with
      the verified PR head ref), `verified` (the marker only) or `unverified`.
      A missing or malformed object keeps today's re-issue unchanged. Only
      standalone, non-security issues use it. #10877: optional `lifecycle`
      (`open|closed|merged`), `base_exists`, `base_read_failed`,
      `tracking_open`, `tracking_read_failed` (`true` only) and `closed_head_ref` (an `ai/issue-<n>`
      head) let a `descope` or `operator_step` fix-up follow the owning PR
      (fixup_triage_route); a malformed value is dropped and never makes the
      owner `unverified`.
      Optional `implementation_pr` (issues only, #9809): the issue's own open
      implementation PR (`impl-pr` below). For the stops in
      EXISTING_PR_ROUTED_STOPS, reset_ops then posts the judge's note on that
      PR, dispatches its review and clears the stop label instead of posting
      `/approved` (implement.yml refuses it with `existing_pr`). Switch
      UNBLOCK_EXISTING_PR_ROUTING_ENABLED (unset, empty or `true` on; `false`
      off; any other value off with a warning). A malformed value is dropped.
      Optional `own_prs` (issues only, #10241): `{"status": "ok"|"unknown",
      "prs": [{"number", "head_sha", "mergeable_state", "head_gate",
      "ci_final", "lease_wait"}]}`, the issue's own open pull requests (`own-prs`
      below). For a standalone issue a `reissue` verdict is refused (one
      comment ending in `<!-- ai:unblock-wait:v1 item=<n> reason=own_pr_green|
      own_pr_lease_wait|own_pr_unknown pr=<m|unknown> -->`, nothing created or
      closed) while one of them has an `ai-review/head-gate` success, carries
      the merge-lease wait label, has an `unknown` head-gate, or the read was
      `unknown`; a re-issue that
      goes ahead comments "Superseded by #<new>" on each other own PR and
      closes it. Switch UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED (only `false`
      turns it off). A malformed value is `unknown`.
  followup --context-file PATH --fixup N [--done-text TEXT]
      The reset to run once the fix-up issue N of a `descope` or
      `operator_step` verdict has merged (Q11).
  hold-followup --context-file PATH --kind KIND --ref REF
      The same reset, once the condition of a `wait` hold (or an operator-step
      hold) is met: KIND and REF are the hold marker's `hold=` and `ref=`.
      Phase 5a (#10658): `followup --operator-step NAME` and
      `hold-followup --kind placeholder_retired --resumed-dark` put one
      script-written comment first ("Operator step `NAME` is recorded in
      <tracker link>. This item continues with that code off; ..."), then the
      same reset: the item resumes with the `_UNSET_OPERATOR_STEP` code off.
  followup-handoff --context-file PATH --fixup N --verdict descope|operator_step [--done-text TEXT]
      Instead of that reset, when the context carries a `protected_rejection`
      (the item is still held by an automation-path rejection that the
      verdict followed, #7287): the operator handoff ops with
      `handoff_retry: true` on the WARNING, so a failed write is retried.
  integration-cap-route --context-file PATH --state-file PATH --pr-facts-file PATH --decision-file PATH
      Issue #11273 (re-issue of #11203): for a project at `project-failed`
      whose trusted state shows the integration lifetime dispatch cap
      (`integration_sync_last_error` "lifetime dispatch cap (<n>) reached"),
      the judge never asks the model (which used to answer with a
      placeholder `operator_step` nobody could complete). Prints
      `{"route": "none"|"resume"|"hold"|"park", "reason": s, "pr": n|null,
      "verdict": {...}|null, "ops": [...], "merge_text": s}`. `--pr-facts-file`
      is the integration PR read (`{state, merged, mergeable, mergeable_state,
      base_ref}`, `{}` when unread). `resume`: the PR is merged or merges
      without conflicts, so a `retry_budget` verdict (its reset posts
      `/judge_resume --reset-recovery`; its round marker gives the poller's
      counter reset a new round). `hold`: a `pr_mergeable` wait whose reason
      names the conflicting files and the exact merge. `park`: no open
      integration PR or no allowed verdict (a clean PR without `retry_budget`
      included), so a `needs_human` (or `telegram`) op, then a comment with
      that text. Never an `operator_step`. `none`: not this failure.
  own-pr-hold-handback --context-file PATH --kind KIND --ref REF --pr-facts-file PATH
      Issue #11787: an issue parked at `needs-human` whose open `pr_on_branch`
      hold waits on its own implementation pull request, while that pull
      request is approved and green, waits on itself. Prints
      `{"decision": "handback"|"keep", "reason": s, "pr": n|null, "ops": [...]}`.
      `handback` only when UNBLOCK_OWN_PR_HOLD_HANDBACK_ENABLED is not `false`
      (any case; default on), KIND is `pr_on_branch`, the item is an issue at
      stop `needs-human` carrying both `ai:needs-human` and `ai:done`, the
      hold's PR is listed in the context's `own_prs` (status `ok`) with a
      pipeline `head_gate` and `ci_final` success and a mergeable state other
      than `dirty` / `draft`, and `--pr-facts-file` (the hold check's PR read)
      shows it open, unmerged, based on the hold's branch, on the same head
      as the `own_prs` entry, with no `[skip ai]` title and no
      MERGE_LEASE_HOLD_LABELS label (the merge lease would refuse it). Its
      ops are exactly one `remove_label ai:needs-human`: the normal merge path
      owns the PR again; nothing merges it here. Otherwise `keep` with one of
      disabled, not_pr_on_branch, not_needs_human, no_done_label,
      own_prs_unavailable, not_own_pr, not_green, not_mergeable,
      facts_unavailable, base_mismatch, head_moved, pr_owner_hold,
      hold_labels_unknown. A mergeable state of `unknown` keeps the hold as
      not_mergeable. unblock_judge.yml forwards MERGE_LEASE_HOLD_LABELS
      (#11861); when it is absent from the environment (a direct run), only
      the default hold-label list is known, so any PR label outside the `ai:`
      namespace keeps the hold as hold_labels_unknown.
      `own_prs` is written only while UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED is
      on; with it `false` every hold is kept as own_prs_unavailable.
  integration-rearm-decide --state-file PATH --pr-facts-file PATH --hold-body-file PATH [--per-head N]
      Issue #11513: while a lifetime-cap `pr_mergeable` hold is open, whether
      to dispatch one more review run (the integration conflict resolver) for
      the current default-branch head (`base_sha` in the PR facts). Prints
      `{"decision": "dispatch"|"skip", "reason": s, "main_sha": sha|"",
      "attempts": n, "marker": line|""}`. The head the resolver already failed
      on (`integration_conflict_episode_base_sha`) is marked spent
      (`attempts=99`, never a dispatch); any other
      head gets at most N attempts (default 2, clamped 1..5). `marker` is the
      `<!-- ai:integration-rearm:v1 main_sha=<sha> attempts=<n> -->` line the
      judge writes into the hold comment before it dispatches. No API call.
  fixup-route --verdict-file PATH --context-file PATH
      Prints `{"route": "legacy"|"none"|"refuse"|"check_protection"|"head",
      "reason": s, "verdict": {...}}` for a standalone trusted PR (#10383).
      `check_protection` asks the judge for one branches read
      (`pr_head_protected`). On `refuse` a `descope` / `operator_step` verdict
      is rewritten, when the needs-human digest is on, to `close` with
      `terminal_reason: "fixup_head_unroutable"`, so the judge records a close
      and parks the PR instead of filing a fix-up that cannot be planned; any
      other verdict comes back unchanged. A harness-routed verdict is `none`;
      a mixed one becomes the same parking close (so the scanner sees it as
      parked) with `parked_verdict`, `instructions` and `target_repo` kept, so
      `plan` parks the PR and still files the heal report for the
      harness-owned half once. A rewritten answer carries `"action": "park"`.
      A self-hosted runtime fix-up (see `plan`, #10973) is `none` with reason
      `self_hosted_runtime` and its verdict unchanged. Without `pr_state` /
      `pr_default_branch` a validated head that is not `ai/issue-<n>` is
      `refuse` with reason `head_unverified_unroutable` while
      UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED is on (#11921).
  ci-owner --item-file PATH --repo R [--outside-fences]
      Reads the already-fetched item JSON and prints
      `{"pr": n|null, "reason": s, "declared_branch": s|null}`: the pull
      request that owns a CI-failure issue (label `ai:check-triage` /
      `ai:check-triage-escalated`, or the `check-failure-triage:pr=` marker),
      and the issue's single line-anchored integration branch. Conflicting PR
      numbers or a URL into another repository give `pr: null`. A triage
      issue keyed on a failing default branch (a valid
      `<!-- check-failure-triage:base=<ref> -->` on line 5, after the
      fp/gen/root/pr header lines, #9674) also gives `pr: null`, with
      `reason: "base_keyed"`: its PR is only an example, so a re-issue keeps
      the default branch (#10040). `--outside-fences` (#10877, fix-up
      routing) reads the body with fenced code blocks removed, so a marker
      quoted inside a fence names no owner.
  impl-pr --graphql-file PATH --item N --repo R --pipeline-login L
      Reads the already-fetched GraphQL response (open `ai/issue-<N>` head PRs
      and the issue's cross-referencing PRs) and prints `{"pr": n|null,
      "reason": "head_branch"|"closes"|"none"|"ambiguous"|"unreadable"}`: a
      same-repository `ai/issue-<N>` head PR, else exactly one open
      same-repository PR by the pipeline login or a repository member whose
      body closes the issue (#9809).
  own-prs --graphql-file PATH --item N --repo R --pipeline-login L
      Reads the impl-pr GraphQL response (#10241; its `pullRequests` nodes
      carry head SHA, merge state, author, labels and the head commit's
      `ai-review/head-gate` / `ci/final` statuses) and prints `{"status":
      "ok"|"unknown", "prs": [...]}`: the open same-repository `ai/issue-<N>`
      PRs by the pipeline login. A status counts only when the pipeline login
      posted it. An unreadable shape, a further page or an empty login with a
      candidate is `unknown`, never an empty list.
  source-issue --graphql-file PATH --pr N --issue N --repo R
      Issue #11958: reads the own-prs GraphQL response (head `ai/issue-<N>`,
      number N; its issue node carries `state` and labels) and prints
      `{"status": "ok", "number", "state": "open"|"closed", "labels",
      "other_open_prs": [n]}` (open same-repository `ai/issue-<N>` PRs other
      than --pr, any author) or `{"status": "unknown", "reason"}`. The judge
      writes it to the context as `source_issue` for a trusted PR bound to
      issue N by its head; `plan` for a PR `reissue` / `close` then comments
      on that issue (`<!-- ai:unblock-source-issue:v1 pr=<p> issue=<n>
      verdict=reissue|close -->`) and closes it as not planned, last, with
      `source_issue: true` on both ops (see _source_issue_ops for the skips).
  own-pr-guard --context-file PATH [--require-facts]
      Prints `{"outcome": "proceed"|"refused"|"disabled", "reason", "pr",
      "body"}`: the #10241 refusal of a `reissue` verdict (see `own_prs`).
      `--require-facts` treats a standalone issue context without `own_prs` as
      `unknown`.
  fixup-delivered-body --item-file PATH --repo R --pipeline-login L
      Reads the already-fetched item JSON and prints `{"status": "ok"|"skip",
      "reason": s, "target_branch": s|null, "paths": [s]}` for the unblock
      judge's fix-up-delivered close (#8530): a pipeline-authored
      `ai:workflow-heal` issue's single `Target branch:` and the paths under
      `## Affected files`. Any unparsed line there is a skip.
  regrant --context-file PATH --rejection-file PATH
      For a scope-blocked issue whose newest automation-path rejection
      (`unblock_ledger.py automation-rejection`) the current guard now grants:
      a comment ending in `<!-- ai:unblock-regrant:v1 item=<n> run=<r> -->`,
      then the stop's resume command. No verdict, no operator step.
  fixup-escalate --context-file PATH --origin N
      For a blocked fix-up issue the judge filed for item N: one entry in the
      `ai:operator-step` issue, a comment ending in
      `<!-- ai:unblock-fixup-escalated:v1 item=<n> -->`, and one WARNING. The
      judge never files a fix-up for a fix-up.
  cancel-fixups --issues-file PATH --item N --trusted-login LOGIN
      Issue #11082: `{"fixups": [n]}`, the open issues in the file that are
      unblock fix-ups of item N (pipeline-authored, first non-blank body line
      exactly `<!-- ai:unblock-fixup:v1 item=N round=<k> -->`), at most 10.
      The judge writes them to the context as `cancel_fixups`; `plan` for a
      verified `cancelled` verdict (`cancel_evidence.status == "verified"`)
      closes the item `not_planned` with `ai:unblock-closed`, comments on and
      closes each of them `not_planned` (comment ending in
      `<!-- ai:unblock-cancelled:v1 item=N fixup=<f> -->`), and sends one
      DEBUG message (no WARNING or CRITICAL page).

Output: one JSON line `{"ops": [...]}`. Operations:
  {"op": "comment", "issue": n, "body": s}
      (optional `"created_ref": true`, #10241: the executor replaces the
      literal `{created_issue}` in the body with the number of the issue an
      earlier `create_issue` op of the same run created, and skips the
      comment when none was created)
  {"op": "add_labels", "issue": n, "labels": [s]}
  {"op": "remove_label", "issue": n, "label": s}
  {"op": "create_issue", "title": s, "body": s, "labels": [s], "wait_on": n}
      (`wait_on`: after creating, post the wait marker naming the new issue
      on item n; optional `"followup_item": n`, #11990, only on an
      `accept_with_followup` follow-up: when it equals the judged item and
      UNBLOCK_FOLLOWUP_DEDUPE_ENABLED is on, the executor comments the body
      on the oldest open pipeline-authored follow-up of item n, matched by
      `<!-- ai:unblock-followup:v1 item=n -->` or the legacy first line,
      instead of creating another issue; #12673: for a pull request item
      with no such follow-up it reuses the newest open review-findings
      follow-up of the PR instead, matched by the exact title and the
      `AI_REVIEW_UNREACHABLE_FOLLOWUP pr=n` line, unless it is routed
      `pr_branch` or the body carries an `Integration branch:` line)
  {"op": "edit_files_touched", "issue": n, "paths": [s]}
  {"op": "operator_step", "key": s, "source": s, "steps": [...]}
      (issue #11213: an `operator_step` verdict with `no_code_change: true`
      and no placeholder gives only this op, a hold comment ending in the
      #9484 `escalated=operator_step ref=NO_CODE_CHANGE` marker and an
      "Operator handoff for #" WARNING, no fix-up)
  {"op": "auto_decision", "issue": n, "decision": {...}}
  {"op": "close", "issue": n, "reason": "not_planned", "pr": bool}
  {"op": "dispatch_review", "pr": n}
  {"op": "telegram", "level": s, "text": s}
  {"op": "heal_report", "issue": n, "kind": "issue", "label": s, "sendable": bool,
   "fingerprint": s, "reason": s, "harness_paths": [s], "project_paths": [s]}
      (the work belongs in shubhodeep1/coding-workflows: send an issue-kind
      workflow failure heal report for item n, also for a pull request, with
      its block label when the heal intake accepts it (HEAL_REPORT_LABELS),
      else another accepted label on the item. With no accepted label the
      op is `"kind": "unblock_harness"`, `"label": ""`, `"sendable": true`
      and `"harness_change": s` (the verdict's instructions, else its
      reason, one line, at most 1,000 characters; #10642, switch
      UNBLOCK_HARNESS_REPORT_UNLABELLED_ENABLED, default on). With that
      switch `false`, an empty label and `sendable: false` mean no report
      can be sent)
  {"op": "hold_request", "issue": n, "fingerprint": s, "body": s}
      (a project item routed to the harness: post `body`, which ends with
      `<!-- ai:unblock-harness-hold-request:v1 item=<n> fingerprint=<fp> -->`,
      on tracking issue n)
  {"op": "needs_human", "issue": n, "kind": s, "stop": s, "reason": s}
      (a ledger-forced terminal verdict, every round spent: park the item in
      the needs-human digest, scripts/operator_step_issue.py needs-human park,
      instead of closing it; only when the context's `needs_human_digest` is
      true, which unblock_judge.sh sets from NEEDS_HUMAN_DIGEST_ENABLED)

Chain lineage in titles. `reissue`, `accept_with_followup`, `descope` and
`operator_step` each open a new issue whose title starts with a chain prefix
(`Re-issue of #N: `, `Follow-up to #N: `, `Unblock descope for #N: `, `Unblock
operator step for #N: `). `unblock_ledger.py decide` counts those prefixes and
takes the four verdicts off the menu at MAX_CHAIN_DEPTH (see its "Chain depth
cap"). A PR title carries no prefix, so for a trusted PR the new issue's title
is built from `chain_title` when that has chain prefixes; the count then
survives the PR hop (#9190 -> #9261 -> PR #9283 -> #9670). A `descope` on an
item of an orchestrator project whose verdict carries `dropped_scope` also
files a `Follow-up to #N: ` issue naming the dropped scope, ending with
`Refs #<tracking>` (#10772, switch UNBLOCK_DESCOPE_FOLLOWUP_ENABLED, default on).

Harness routing (Phase 3 of docs/plans/validation-failure-harness-routing-plan.md,
switch UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED, default on; `false` restores
the old behaviour): a `retry_budget`, `descope`, `reissue`,
`accept_with_followup` or `operator_step` verdict whose `target_repo` is
`harness`, or whose instructions name only harness-owned paths (classified
with workflow_failure_heal.classify_validation_paths against SUPPORT_DIR and
TARGET_DIR), files no fix-up: a comment, a `heal_report`, for a project a
`hold_request`, and a DEBUG Telegram message. A `consumer` verdict naming
both harness and project paths keeps its fix-up and adds a `heal_report`.
Never applied in shubhodeep1/coding-workflows itself or to `ai:security`
issues.

Resume commands are the existing ones (Q10): on a project's tracking issue
`/re-security-pass`, `/revalidate`, `/judge_resume --reset-recovery`; on an
issue `/approved` (after `ai:awaiting-approval`), `/answer`, `/reclarify`;
on a pull request a review dispatch. `/judge_resume --reset-recovery` (and
`--force`) also resets the project's integration-sync lifetime conflict
counter, at most once per unblock round (issue #11212; the poller's
judge_resume_reset_integration_sync_counter). Comments are posted with the pipeline's
GH_PAT identity, which those handlers accept as a trusted human comment.

Model-written text (reason, instructions, answer) never starts a line of a
comment or body: the poller's command handlers match `/judge_resume`,
`/revalidate` and `/re-security-pass` at the start of any comment line, so
every such field follows a fixed label (`Change: `, `Why: `, ...). The ledger
already folds each field onto one line.

No GitHub API calls and no network (CLAUDE.md §15). Exit 0 ok, 1 bad
arguments, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from security_dependency import security_dependency_number

SOURCE_REPO = "shubhodeep1/coding-workflows"
PROJECT_VALIDATION_STOPS = ("validation-failed", "validate-failed", "harness-broken")
CLARIFY_STOPS = ("clarify-failed", "clarify-respond-failed", "plan-failed")
GUARD_STOPS = ("scope-blocked", "destructive-blocked")
# Issue stops whose reset posts `/approved` (or re-plans); with an open
# implementation PR the reset goes to that PR instead (#9809).
# #10796: a watchdog-stall issue (kind 2: validating, security pass) usually has
# an open PR, where `/approved` does nothing; route it through that PR.
EXISTING_PR_ROUTED_STOPS = ("needs-human", "blocked", "implement-diagnose-failed", "watchdog-stall") + GUARD_STOPS
IMPL_PR_TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
CLOSED_LABEL = "ai:unblock-closed"
SECURITY_LABEL = "ai:security"
SECURITY_FINDING_MARKER_PREFIX = "<!-- ai:security-finding:"
SECURITY_FINDING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")
INTEGRATION_BRANCH_LINE_RE = re.compile(r"^\s*(?:-\s*)?(?:\*\*Integration branch:\*\*|Integration branch:)\s*`?\s*([^`\n]+?)\s*`?\s*$", re.MULTILINE)
TARGET_BRANCH_LINE_RE = re.compile(r"^\s*(?:-\s*)?(?:\*\*Target branch:\*\*|Target branch:)\s*(?:`\s*([^`\n]+?)\s*`(?:\s.*)?|([^`\s]+))\s*$", re.MULTILINE)
SECURITY_BRANCH_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
# Issue #11436: a host-only conflict re-issue (the conflict resolver's
# `conflict-host-only` stop) carries the source issue's spec, approved plan
# pointer and source branch. The quoted spec is capped at the source, after
# rendering, and so the whole body stays under GitHub's 65,536-char limit.
HOST_ONLY_REISSUE_STOP = "conflict-host-only"
REISSUE_SOURCE_MARKER_PREFIX = "<!-- ai:reissue-source:v1"
REISSUE_SPEC_MAX_CHARS = 20000
REISSUE_SPEC_RENDER_MAX_CHARS = 40000
REISSUE_BODY_SAFE_MAX_CHARS = 60000
REISSUE_SPEC_MIN_BUDGET = 200
REISSUE_SPEC_MENTION_RE = re.compile(r"@(?=[A-Za-z0-9])")
# `Tracking issue:` is also read by unanchored parsers (orchestrate_force_tick.sh,
# implement_diagnose_post_codex_failure.sh), so a `>` quote alone does not hide it.
REISSUE_SPEC_TRACKING_RE = re.compile(r"(tracking issue):", re.IGNORECASE)
# `Re-issued from #N` is read as lineage by unanchored parsers
# (orchestrate_poll_process.sh count_noop_ancestors / surface_reissue_closed_without_pr);
# the repo's `Re-issued from (untrusted) #` convention (workflow_failure_heal.py) hides it.
REISSUE_SPEC_REISSUED_FROM_RE = re.compile(r"(re-issued from)\s*#", re.IGNORECASE)
REISSUE_SPEC_QUOTED_PHRASE = "(quoted below)"
REISSUE_SPEC_NOT_QUOTED_PHRASE = "(not embedded here; see the note at the end of this section)"
REISSUE_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# Issue #12568: open review follow-ups of the closed PR (review_apply_fixes.sh
# files them as the pipeline login with an exact marker line for the PR) are
# quoted in the host-only re-issue under their own heading, before the spec.
# A follow-up whose findings were all embedded gets the marker
# `<!-- ai:reissue-followup:v1 pr=<p> issue=<n> -->`; the conflict resolver
# retires only the follow-ups it finds marked in the body it created.
REISSUE_FOLLOWUPS_MAX = 10
REISSUE_FOLLOWUPS_RENDER_MAX_CHARS = 30000
REISSUE_FOLLOWUP_SOURCE_MAX_CHARS = 20000
REISSUE_FOLLOWUP_NAMED_MAX = 20
REISSUE_FOLLOWUP_MARKER_PREFIX = "<!-- ai:reissue-followup:v1"
REISSUE_FOLLOWUPS_HEADING = "## Open review findings of the closed pull request"
# Room kept after the findings for the spec heading or its "Not embedded"
# line, the Integration branch / Depends on lines and the provenance line.
REISSUE_FOLLOWUPS_BODY_RESERVE = 1000
# Room kept inside the findings section for its closing "and more" line.
REISSUE_FOLLOWUPS_TAIL_RESERVE = 500
# Later review rounds' comments kept per follow-up, and omitted follow-ups
# named in the tail (#12568).
REISSUE_FOLLOWUP_COMMENTS_MAX = 50
REISSUE_FOLLOWUPS_OMITTED_MAX = 50
REISSUE_FOLLOWUPS_OMITTED_NAMED = 5
REISSUE_FOLLOWUP_LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}(?:\[bot\])?")
REISSUE_FOLLOWUP_PATH_RE = re.compile(r"[A-Za-z0-9._/@+-]{1,200}")
REISSUE_FOLLOWUP_RANGE_RE = re.compile(r"[A-Za-z0-9 ,?-]{1,40}")
REISSUE_FOLLOWUP_HEADING_RE = re.compile(r"^### `([^`\n]*)` \(lines ([^)\n]*)\)\s*$")
# The routing sentence review_apply_fixes.sh writes above a follow-up's
# Target branch line; dropped so the re-issue never reads as a routed follow-up.
REISSUE_FOLLOWUP_ROUTING_PREFIX = "This follow-up holds "
# A PR head a fix-up issue may be routed to as its Integration branch (#9938).
PR_FIXUP_HEAD_REF_RE = re.compile(r"^ai/issue-[0-9]+$")
# #10383: heads a fix-up is never routed to, whatever the PR (release and
# integration branches); the default branch and protected branches too.
FIXUP_HEAD_REFUSED_REFS = ("stable", "promote-candidate")
FIXUP_PROJECT_HEAD_RE = re.compile(r"^orchestrator/project-[1-9][0-9]*$")
# Issue #11795: a project state `status` / `final_merge_status` token.
PROJECT_STATE_TOKEN_RE = re.compile(r"^[a-z_-]{1,40}$")
PROJECT_FINISHED_STATUSES = ("complete", "abandoned")
# Terminal `final_merge_status` values: the poller writes `superseded-by-main`
# when the project's content already reached the default branch
# (orchestrate_poll_process.sh), and treats it as terminal like `merged`.
PROJECT_FINISHED_FINAL_STATUSES = ("merged", "superseded-by-main")
# The `final_merge_error` mark_integration_branch_missing_failed
# (orchestrate_poll_process.sh) writes with `final_merge_status=failed` when the
# project's integration branch is gone; it keeps `integration_branch` set.
PROJECT_MISSING_BRANCH_ERROR_RE = re.compile(r"^Integration branch '([^'\s]{1,255})' is missing\. ")
FIXUP_HEAD_UNROUTABLE_REASON = "fixup_head_unroutable"
FIXUP_ROUTE_REASON_MAX = 600
MAX_COMMAND_TEXT = 300
# The issue's own open pull requests (#10241, G1-G3).
OWN_PR_STATUS_STATES = ("success", "pending", "failure", "error", "absent", "unknown")
OWN_PR_GUARD_REASONS = ("own_pr_unknown", "own_pr_green", "own_pr_lease_wait")
OWN_PR_MAX = 20
OWN_PR_MERGE_STATE_RE = re.compile(r"^[a-z_]{1,30}$")
OWN_PR_CREATED_PLACEHOLDER = "{created_issue}"
PROTECTED_HANDOFF_VERDICTS = ("descope", "operator_step")
# Chain lineage in titles (see the module docstring); kept equal to
# unblock_ledger.CHAIN_TITLE_PREFIX_PATTERN by tests/test_unblock_judge.py.
_CHAIN_TITLE_PREFIX_RE = re.compile(r"(?:Re-issue of|Follow-up to|Unblock (?:descope|operator step|fix-up) for) #[1-9][0-9]*: ")
PROTECTED_HANDOFF_MAX_PATHS = 100
PROTECTED_HANDOFF_SHOWN_PATHS = 20
PROTECTED_HANDOFF_PATH_MAX_LEN = 300
HARNESS_REPO = SOURCE_REPO
TARGET_REPO_GUARD_VERDICTS = ("retry_budget", "descope", "reissue", "accept_with_followup", "operator_step")
# A candidate path in verdict instructions: no spaces, quotes or backticks.
HARNESS_PATH_TOKEN_RE = re.compile(r"[^\s`'\"<>()\[\]{},;]+")
HARNESS_PATH_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}$")
HARNESS_BARE_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+\.(?:md|py|sh|yml|yaml|json|toml|txt|js|ts|mjs|cjs)$")
HARNESS_PATH_PREFIXES = (".github/", ".claude/", "validation/", "workflow-templates/")
# Well-known file names without an extension, accepted bare or as a last segment.
HARNESS_EXTENSIONLESS_NAMES = frozenset(("Makefile", "Dockerfile", "Pipfile", "Procfile", "Gemfile", "LICENSE", "CODEOWNERS"))
HARNESS_MAX_PATH_TOKENS = 50
# #10973: the pipeline runtime code the poller and the reusable workflows run
# from the default branch. A self-hosted fix-up touching only these paths must
# land on that branch to take effect (_self_hosted_runtime_fixup).
SELF_HOSTED_RUNTIME_PREFIXES = ("scripts/", ".github/workflows/", "prompts/")
# #10973: the pipeline's resume commands (module docstring, "Resume commands").
# Only these one-word slash tokens are skipped as commands in
# _self_hosted_runtime_fixup; any other (`/src`) may name a project path.
SELF_HOSTED_RESUME_COMMANDS = frozenset(("/judge_resume", "/revalidate", "/re-security-pass", "/approved", "/answer", "/reclarify"))
# A slash token made only of path characters (`src/config`); one that
# _instruction_paths skips as not file-like may still name project-side work.
HARNESS_SLASH_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?$")
HARNESS_SHOWN_PATHS = 20
HARNESS_HOLD_FP_RE = re.compile(r"^[0-9a-f]{12}$")
HARNESS_HOLD_MARKER_PREFIX = "<!-- ai:unblock-harness-hold-request:v1"
# The labels the heal intake accepts on an issue-kind report: a copy of
# workflow_failure_heal.HUMAN_NEEDED_LABELS (a test keeps the two equal).
HEAL_REPORT_LABELS = (
	"ai:needs-human",
	"ai:check-triage-escalated",
	"ai:destructive-blocked",
	"ai:scope-blocked",
	"ai:harness-broken",
	"ai:resolver-escalated",
	"ai:security-pass-failed",
)
# CI-failure issues and the PR that owns them (#7032). check_failure_triage.sh
# writes both the label and the marker; unblock re-issues copy the marker.
CHECK_TRIAGE_LABELS = ("ai:check-triage", "ai:check-triage-escalated")
CHECK_TRIAGE_PR_MARKER_RE = re.compile(r"^ {0,3}<!-- check-failure-triage:pr=([0-9]{1,9}) -->[ \t]*$", re.MULTILINE)
CHECK_TRIAGE_PR_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?\*\*Pull request:\*\*\s*https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([0-9]{1,9})(?![0-9])",
	re.MULTILINE,
)
# A triage issue keyed on a failing default branch (#9674): the first four
# body lines are the fp/gen/root/pr header and line 5 names the base ref.
# Mirrors CI_TRIAGE_PARSE_PY in scripts/resolve_integration_ref.sh (#10040).
CHECK_TRIAGE_BASE_HEADER_RES = (
	re.compile(r"<!-- check-failure-triage:fp=[0-9a-f]{64} -->"),
	re.compile(r"<!-- check-failure-triage:gen=[0-9]+ -->"),
	re.compile(r"<!-- check-failure-triage:root=[0-9a-f]{64} -->"),
	re.compile(r"<!-- check-failure-triage:pr=[1-9][0-9]{0,9} -->"),
)
CHECK_TRIAGE_BASE_MARKER_RE = re.compile(r"<!-- check-failure-triage:base=([A-Za-z0-9._/-]{1,200}) -->")
CI_OWNER_STATES = ("superseded", "open", "verified", "unverified")
# #10877: the owning PR's lifecycle, read by the triage fix-up route only.
CI_OWNER_LIFECYCLES = ("open", "closed", "merged")
CI_OWNER_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
# A fix-up that already delivered a heal issue's fix (#8530): the issue's
# `## Affected files` entries, `- owner/repo: `path`` (the repository part may
# be backticked, a note without backticks may follow the path) or
# `- `owner/repo:path``. A second backticked token on the line does not parse.
FIXUP_DELIVERED_HEAL_LABEL = "ai:workflow-heal"
FIXUP_DELIVERED_AFFECTED_ENTRY_RE = re.compile(
	r"^\s*[-*]\s+(?:`?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)`?:\s+`([^`\n]+)`|`([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+):([^`\n]+)`)(?:\s[^`]*)?$"
)
FIXUP_DELIVERED_PATH_RE = re.compile(r"^[A-Za-z0-9._@+-][A-Za-z0-9._/@+-]{0,199}$")
FIXUP_DELIVERED_MAX_PATHS = 50


class UsageError(Exception):
	"""Bad arguments: exit 1."""


class InputError(Exception):
	"""An unreadable input file: exit 2."""


class _Parser(argparse.ArgumentParser):
	def error(self, message: str) -> None:
		raise UsageError(message)


def _read_json(path: str, flag: str) -> object:
	try:
		return json.loads(Path(path).read_text(encoding="utf-8"))
	except (OSError, UnicodeDecodeError, ValueError) as exc:
		raise InputError(f"cannot read {flag} {path}: {exc}") from exc


def _one_line(text: str) -> str:
	return " ".join(str(text or "").split())[:MAX_COMMAND_TEXT]


def _safe_branch_ref(branch: str) -> bool:
	return (
		bool(SECURITY_BRANCH_REF_RE.fullmatch(branch)) and ".." not in branch and "//" not in branch
		and not branch.endswith(("/", ".", ".lock"))
	)


def _check_triage_base_keyed_ref(body: str) -> str | None:
	"""The base ref of a base-keyed triage body (#9674), or None.

	Same rule as CI_TRIAGE_PARSE_PY in scripts/resolve_integration_ref.sh
	(#10040): CRLF is normalised, lines 1-4 must be the exact fp/gen/root/pr
	header, line 5 the base marker, and the ref must not contain `..`. A base
	marker anywhere else, or one that fails these checks, is not read.
	"""
	lines = (body if isinstance(body, str) else "").replace("\r\n", "\n").split("\n")
	if len(lines) < 5:
		return None
	if not all(pattern.fullmatch(lines[index]) for index, pattern in enumerate(CHECK_TRIAGE_BASE_HEADER_RES)):
		return None
	match = CHECK_TRIAGE_BASE_MARKER_RE.fullmatch(lines[4])
	if match is None or ".." in match.group(1):
		return None
	return match.group(1)


def _ci_owner_body_outside_fences(body: str) -> str:
	"""The body without fenced code blocks (#10877), same rule as
	check_triage_resolution._lines_outside_fences: a quoted marker is not
	routing metadata."""
	fence: str | None = None
	kept: list[str] = []
	for line in body.replace("\r\n", "\n").split("\n"):
		match = re.match(r" {0,3}(`{3,}|~{3,})", line)
		if fence is None:
			if match:
				fence = match.group(1)
				continue
			kept.append(line)
		elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not line[match.end():].strip():
			fence = None
	return "\n".join(kept)


def ci_owner_candidate(body: str, labels: list[str], repo: str) -> dict:
	"""The PR that owns a CI-failure issue, from its body only (no network)."""
	body = body if isinstance(body, str) else ""
	markers = {int(match.group(1)) for match in CHECK_TRIAGE_PR_MARKER_RE.finditer(body)}
	if not markers and not any(label in CHECK_TRIAGE_LABELS for label in labels):
		return {"pr": None, "reason": "not_ci_failure"}
	# #10040: a base-keyed issue's PR is only the example it was first seen
	# on; no owner, so its fix work stays on the failing default branch.
	if _check_triage_base_keyed_ref(body) is not None:
		return {"pr": None, "reason": "base_keyed"}
	numbers = set(markers)
	foreign = False
	for match in CHECK_TRIAGE_PR_LINE_RE.finditer(body):
		if match.group(1).lower() == repo.lower():
			numbers.add(int(match.group(2)))
		else:
			foreign = True
	numbers.discard(0)
	if len(numbers) > 1:
		return {"pr": None, "reason": "conflicting_pr"}
	if not numbers:
		return {"pr": None, "reason": "foreign_repo" if foreign else "no_pr"}
	return {"pr": numbers.pop(), "reason": "marker" if markers else "pull_request_line"}


def declared_integration_branch(body: str) -> str | None:
	"""The single valid line-anchored `Integration branch:` value, or None."""
	branches = {match.group(1).strip() for match in INTEGRATION_BRANCH_LINE_RE.finditer(body if isinstance(body, str) else "")}
	if len(branches) != 1:
		return None
	branch = branches.pop()
	return branch if _safe_branch_ref(branch) else None


def _ci_owner(raw: object) -> dict | None:
	"""Validate the shell's owning-PR facts; anything malformed is `unverified`."""
	if raw is None:
		return None
	unverified = {"state": "unverified"}
	if not isinstance(raw, dict):
		return unverified
	number, state = raw.get("number"), raw.get("state")
	head_sha, head_ref = raw.get("head_sha"), raw.get("head_ref")
	if isinstance(number, bool) or not isinstance(number, int) or number < 1 or state not in CI_OWNER_STATES or state == "unverified":
		return unverified
	if head_sha is not None and (not isinstance(head_sha, str) or not CI_OWNER_SHA_RE.fullmatch(head_sha)):
		return unverified
	if head_ref is not None and (not isinstance(head_ref, str) or not _safe_branch_ref(head_ref)):
		return unverified
	if state == "superseded" and head_sha is None:
		return unverified
	if state == "open" and head_ref is None:
		return unverified
	# #10877: extra facts for the triage fix-up route. A malformed value is
	# dropped (None), never a reason to mark the owner unverified, so the
	# reissue path above is unchanged.
	base_ref, lifecycle = raw.get("base_ref"), raw.get("lifecycle")
	return {
		"number": number, "state": state, "head_sha": head_sha, "head_ref": head_ref,
		"base_ref": base_ref if isinstance(base_ref, str) and _safe_branch_ref(base_ref) else None,
		"lifecycle": lifecycle if lifecycle in CI_OWNER_LIFECYCLES else None,
		"base_exists": raw.get("base_exists") is True,
		# The closed or merged PR's `ai/issue-<n>` head the poller's binding
		# needs; only the project route reads it.
		"closed_head_ref": raw.get("closed_head_ref") if isinstance(raw.get("closed_head_ref"), str) and PR_FIXUP_HEAD_REF_RE.fullmatch(raw.get("closed_head_ref")) else None,
		"base_read_failed": raw.get("base_read_failed") is True,
		"tracking_open": raw.get("tracking_open") is True,
		"tracking_read_failed": raw.get("tracking_read_failed") is True,
	}


def _fixup_delivered_path_ok(path: str) -> bool:
	return (
		bool(FIXUP_DELIVERED_PATH_RE.fullmatch(path)) and "//" not in path
		and not path.endswith("/") and ".." not in path.split("/") and "." not in path.split("/")
	)


def fixup_delivered_body(item: object, repo: str, pipeline_login: str) -> dict:
	"""The local checks of the fix-up-delivered close (#8530), no network.

	For a pipeline-authored `ai:workflow-heal` issue: its single `Target
	branch:` value and the repo-relative paths it lists under `## Affected
	files`. Every other shape is `skip` with a fixed reason, and any line in
	that section that does not parse is `affected_files_unparsed`, so an
	unread line never lets a partial fix close the issue.
	"""
	def skip(reason: str) -> dict:
		return {"status": "skip", "reason": reason, "target_branch": None, "paths": []}

	if not isinstance(item, dict) or "pull_request" in item:
		return skip("not_applicable")
	labels = [label.get("name") for label in item.get("labels") or [] if isinstance(label, dict)]
	if FIXUP_DELIVERED_HEAL_LABEL not in labels:
		return skip("not_heal")
	user = item.get("user") if isinstance(item.get("user"), dict) else {}
	author = user.get("login") if isinstance(user.get("login"), str) else ""
	if not author or not pipeline_login or author != pipeline_login:
		return skip("untrusted_body")
	body = item.get("body") if isinstance(item.get("body"), str) else ""
	lines = body.splitlines()
	# One line at a time: on the whole body the pattern's trailing `\s.*` can
	# run into the next line and hide a second `Target branch:` line.
	branches = [
		(match.group(1) or match.group(2) or "").strip()
		for match in (TARGET_BRANCH_LINE_RE.match(line) for line in lines) if match
	]
	if len(branches) != 1 or not _safe_branch_ref(branches[0]):
		return skip("no_target_branch")
	headings = [index for index, line in enumerate(lines) if line.strip().lower() == "## affected files"]
	if len(headings) != 1:
		return skip("no_affected_files")
	paths: list[str] = []
	other_repo = False
	for line in lines[headings[0] + 1:]:
		stripped = line.strip()
		if stripped.startswith(("## ", "---")):
			break
		if not stripped:
			continue
		match = FIXUP_DELIVERED_AFFECTED_ENTRY_RE.match(line)
		if not match:
			return skip("affected_files_unparsed")
		entry_repo = match.group(1) or match.group(3)
		path = (match.group(2) or match.group(4) or "").strip()
		if not _fixup_delivered_path_ok(path):
			return skip("affected_files_unparsed")
		if entry_repo.lower() != repo.lower():
			other_repo = True
		if path not in paths:
			paths.append(path)
		if len(paths) > FIXUP_DELIVERED_MAX_PATHS:
			return skip("affected_files_unparsed")
	if not paths:
		return skip("no_affected_files")
	if other_repo:
		return skip("other_repo_files")
	return {"status": "ok", "reason": "ok", "target_branch": branches[0], "paths": paths}


def _security_reissue_metadata(body: str, labels: list[str], item: int) -> tuple[int | None, str | None, bool]:
	try:
		dependency = security_dependency_number({"number": item, "body": body, "labels": labels})
	except ValueError:
		return None, None, True
	branches = [match.group(1).strip() for match in INTEGRATION_BRANCH_LINE_RE.finditer(body)]
	if not branches:
		branches = [(match.group(1) or match.group(2)).strip() for match in TARGET_BRANCH_LINE_RE.finditer(body)]
	if len(set(branches)) > 1 or any(not _safe_branch_ref(branch) for branch in branches):
		return None, None, True
	return dependency, branches[0] if branches else None, False


def _context(raw: object) -> dict:
	if not isinstance(raw, dict):
		raise UsageError("--context-file must hold a JSON object")
	kind = raw.get("kind")
	if kind not in ("issue", "pr", "project"):
		raise UsageError(f"unknown kind {kind!r}")
	item = raw.get("item")
	if not isinstance(item, int) or item < 1:
		raise UsageError("context 'item' must be a positive integer")
	tracking = raw.get("tracking")
	if tracking is not None and (not isinstance(tracking, int) or tracking < 1):
		raise UsageError("context 'tracking' must be a positive integer or null")
	linked = raw.get("linked_issue")
	if linked is not None and (not isinstance(linked, int) or linked < 1):
		raise UsageError("context 'linked_issue' must be a positive integer or null")
	labels = raw.get("labels") or []
	if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
		raise UsageError("context 'labels' must be a list of strings")
	finding_id = raw.get("security_finding_id")
	if not isinstance(finding_id, str) or not SECURITY_FINDING_ID_RE.fullmatch(finding_id):
		finding_id = None
	pr_author = raw.get("pr_author")
	pr_head_repo = raw.get("pr_head_repo")
	pr_head_sha = raw.get("pr_head_sha")
	pr_trusted = (
		kind == "pr"
		and raw.get("pr_trusted") is True
		and isinstance(pr_author, str)
		and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?", pr_author) is not None
		and isinstance(pr_head_repo, str)
		and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", pr_head_repo) is not None
		and pr_head_repo.lower() == str(raw.get("repo") or "").lower()
		and isinstance(pr_head_sha, str)
		and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", pr_head_sha) is not None
	)
	protected_rejection = _protected_rejection(raw.get("protected_rejection")) if kind == "issue" else None
	security_source_body = raw.get("security_source_body")
	if kind != "issue" or SECURITY_LABEL not in labels or not isinstance(security_source_body, str) or len(security_source_body) > 65536:
		security_source_body = None
	security_depends_on, security_target_branch, security_metadata_unsafe = (
		_security_reissue_metadata(security_source_body, labels, item)
		if security_source_body is not None else (None, None, False)
	)
	if security_source_body is not None and SECURITY_FINDING_MARKER_PREFIX in security_source_body and finding_id is None:
		security_metadata_unsafe = True
	# A trusted PR's linked issue is the lineage source for a PR re-issue; the
	# PR body itself stays author-controlled and is never read for metadata.
	source_body = raw.get("source_issue_body")
	source_labels = raw.get("source_issue_labels")
	pr_source_present = (
		pr_trusted
		and isinstance(source_body, str)
		and len(source_body) <= 65536
		and isinstance(source_labels, list)
		and all(isinstance(label, str) for label in source_labels)
	)
	pr_source_finding_id = None
	pr_source_depends_on, pr_source_target_branch, pr_source_metadata_unsafe = None, None, False
	if pr_source_present:
		linked = raw.get("linked_issue")
		pr_source_depends_on, pr_source_target_branch, pr_source_metadata_unsafe = _security_reissue_metadata(
			source_body, source_labels, linked if isinstance(linked, int) and linked > 0 else item
		)
		if SECURITY_LABEL in source_labels and SECURITY_FINDING_MARKER_PREFIX in source_body:
			marker = re.search(r"<!-- ai:security-finding:(.*?) -->", source_body)
			candidate = marker.group(1) if marker else ""
			if SECURITY_FINDING_ID_RE.fullmatch(candidate):
				pr_source_finding_id = candidate
			else:
				pr_source_metadata_unsafe = True
	# Optional trusted-PR base branch (sent only by the host-only re-issue,
	# issue #6748): the replacement's Integration branch when the linked issue
	# declares none. An invalid value is dropped, never trusted.
	base_branch = raw.get("pr_base_branch")
	pr_base_branch = (
		base_branch
		if pr_trusted and isinstance(base_branch, str) and SECURITY_BRANCH_REF_RE.fullmatch(base_branch)
		and ".." not in base_branch and "//" not in base_branch and not base_branch.endswith(("/", ".", ".lock"))
		else None
	)
	# Optional trusted-PR head ref (#9938): a standalone fix-up for a PR is
	# planned and implemented on its head, where the PR's changes live. Any
	# validated ref reaches the context; fixup_head_route decides whether a
	# fix-up may be routed to it (#10383). Validated like pr_base_branch;
	# invalid is absent.
	head_ref_raw = raw.get("pr_head_ref")
	pr_head_ref = (
		head_ref_raw
		if pr_trusted and isinstance(head_ref_raw, str) and SECURITY_BRANCH_REF_RE.fullmatch(head_ref_raw)
		and ".." not in head_ref_raw and "//" not in head_ref_raw and not head_ref_raw.endswith(("/", ".", ".lock"))
		else None
	)
	# #10383: the trusted PR's state, its repository's default branch and
	# whether the head branch is protected; each is None when absent or invalid.
	pr_state_raw = raw.get("pr_state")
	pr_state = pr_state_raw if pr_trusted and pr_state_raw in ("open", "closed") else None
	default_raw = raw.get("pr_default_branch")
	pr_default_branch = default_raw if pr_trusted and isinstance(default_raw, str) and _safe_branch_ref(default_raw) else None
	protected_raw = raw.get("pr_head_protected")
	pr_head_protected = protected_raw if pr_trusted and isinstance(protected_raw, bool) else None
	# Issue #11795: the project's trusted state fields an accept_with_followup
	# follow-up reads to name the integration branch. Malformed is None.
	project_branch_raw = raw.get("project_integration_branch")
	project_integration_branch = (
		project_branch_raw if isinstance(project_branch_raw, str) and _safe_branch_ref(project_branch_raw) else None
	)
	project_status_raw = raw.get("project_status")
	project_status = (
		project_status_raw if isinstance(project_status_raw, str) and PROJECT_STATE_TOKEN_RE.fullmatch(project_status_raw) else None
	)
	project_final_raw = raw.get("project_final_merge_status")
	project_final_merge_status = (
		project_final_raw if isinstance(project_final_raw, str) and PROJECT_STATE_TOKEN_RE.fullmatch(project_final_raw) else None
	)
	# Issue #11795: a trusted PR's base ref from the judge's pulls read. A key
	# separate from `pr_base_branch`, which a PR reissue reads as its target,
	# so reissue output is unchanged. Malformed or untrusted is None.
	project_pr_base_raw = raw.get("project_pr_base_branch")
	project_pr_base_branch = (
		project_pr_base_raw if pr_trusted and isinstance(project_pr_base_raw, str) and _safe_branch_ref(project_pr_base_raw) else None
	)
	# Issue #11795: a bound child issue's own `Integration branch:` line
	# (declared_integration_branch). Only the parsed branch is kept, never the
	# body; it is used only when it equals `orchestrator/project-<tracking>`.
	project_item_body_raw = raw.get("project_item_body")
	project_declared_integration_branch = (
		declared_integration_branch(project_item_body_raw)
		if kind == "issue" and isinstance(project_item_body_raw, str) and len(project_item_body_raw) <= 65536 else None
	)
	# Issue #11795: the branch the poller recorded as missing (deleted), parsed
	# from the state's `final_merge_error`; only the validated name is kept.
	project_error_raw = raw.get("project_final_merge_error")
	project_error_match = (
		PROJECT_MISSING_BRANCH_ERROR_RE.match(project_error_raw)
		if isinstance(project_error_raw, str) and len(project_error_raw) <= 2000 else None
	)
	project_missing_integration_branch = (
		project_error_match.group(1) if project_error_match and _safe_branch_ref(project_error_match.group(1)) else None
	)
	# Issue #11436: the host-only re-issue's approved-plan comment id and the
	# linked issue's author trust; anything malformed or untrusted is absent.
	plan_id_raw = raw.get("source_plan_comment_id")
	source_plan_comment_id = (
		plan_id_raw
		if type(plan_id_raw) is int and 1 <= plan_id_raw <= 2**63 - 1 and pr_trusted and isinstance(linked, int)
		else None
	)
	# Issue #11958: the PR's own issue (head `ai/issue-<n>`), sent only by the
	# judge for a `reissue` / `close` verdict. Absent is None (no source-issue
	# ops); present but not bound to this trusted PR's head is `unknown`.
	source_issue = _source_issue(raw.get("source_issue"), pr_trusted, pr_head_ref, item) if "source_issue" in raw else None
	# Issue #12568: the closed PR's open review follow-ups (host-only re-issue
	# of a trusted PR only); anything malformed is dropped, so nothing is carried.
	review_followups = _review_followups(
		raw.get("review_followups"), raw.get("review_followups_login"), item, pr_trusted, str(raw.get("stop") or "")
	)
	review_followups_omitted = _review_followups_omitted(raw.get("review_followups_omitted"), review_followups, item)
	return {
		"repo": str(raw.get("repo") or ""),
		"kind": kind,
		"item": item,
		"stop": str(raw.get("stop") or ""),
		"labels": labels,
		"tracking": item if kind == "project" else tracking,
		"has_plan": raw.get("has_plan") is True,
		"linked_issue": linked,
		"title": _one_line(raw.get("title") or ""),
		"chain_title": _one_line(raw["chain_title"])[:400] if pr_trusted and isinstance(raw.get("chain_title"), str) and raw["chain_title"].strip() else None,
		"security_finding_id": finding_id,
		"security_source_body": security_source_body,
		"security_depends_on": security_depends_on,
		"security_target_branch": security_target_branch,
		"security_metadata_unsafe": security_metadata_unsafe,
		"pr_trusted": pr_trusted,
		"pr_author": pr_author if pr_trusted else "",
		"pr_head_repo": pr_head_repo if pr_trusted else "",
		"pr_head_sha": pr_head_sha if pr_trusted else "",
		"needs_human_digest": raw.get("needs_human_digest") is True,
		"protected_rejection": protected_rejection,
		"ci_owner": _ci_owner(raw.get("ci_owner")) if kind == "issue" else None,
		"pr_source_present": pr_source_present,
		"pr_source_finding_id": pr_source_finding_id,
		"pr_source_depends_on": pr_source_depends_on,
		"pr_source_target_branch": pr_source_target_branch,
		"pr_source_metadata_unsafe": pr_source_metadata_unsafe,
		"pr_base_branch": pr_base_branch,
		"implementation_pr": _implementation_pr(raw.get("implementation_pr"), kind, item),
		"pr_head_ref": pr_head_ref,
		"pr_state": pr_state,
		"pr_default_branch": pr_default_branch,
		"pr_head_protected": pr_head_protected,
		"own_prs": _own_prs(raw.get("own_prs"), kind, item) if "own_prs" in raw else None,
		# Issue #11082: open fix-ups of this item a verified `cancelled` closes.
		"cancel_fixups": _cancel_fixup_numbers(raw.get("cancel_fixups"), item),
		"project_integration_branch": project_integration_branch,
		"project_status": project_status,
		"project_final_merge_status": project_final_merge_status,
		"project_pr_base_branch": project_pr_base_branch,
		"project_declared_integration_branch": project_declared_integration_branch,
		"project_missing_integration_branch": project_missing_integration_branch,
		"source_plan_comment_id": source_plan_comment_id,
		"source_issue_author_trusted": raw.get("source_issue_author_trusted") is True and pr_source_present,
		"pr_source_body": source_body if pr_source_present else None,
		"source_issue": source_issue,
		"review_followups": review_followups,
		"review_followups_omitted": review_followups_omitted,
	}


def _review_followup_marker_line(line: str, pr: int) -> bool:
	"""True for an exact review follow-up marker line of PR `pr` (#12568)."""
	return (
		re.fullmatch(rf"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr={pr} route=pr_branch blocking=[0-9]{{1,6}} -->", line) is not None
		or line == f"<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr={pr} -->"
	)


def _review_followups(raw: object, login: object, item: int, pr_trusted: bool, stop: str) -> list[dict]:
	"""The closed PR's open review follow-ups a host-only re-issue carries (#12568).

	Kept only for a trusted PR on the host-only stop, with a valid pipeline
	login: entries (not pull requests) whose `number` is an int in
	[1, 2**31] other than `item`, whose `author` is that login and whose
	`body` (at most 65,536 characters) has a line (CR removed) that is exactly
	the `AI_REVIEW_UNREACHABLE_ROUTE pr=<item> route=pr_branch` or
	`AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<item>` marker. Sorted by number,
	duplicates dropped, at most REISSUE_FOLLOWUPS_MAX. Anything else is `[]`.
	Each kept entry: `{number, body, comments, comments_complete}`.
	`comments` are the bodies of `review_comments` by that login that open
	with the review loop's first line for `item` and carry the exact
	`AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<item>` line (later review rounds,
	review_apply_fixes.sh); `comments_complete` is True only when the
	resolver says they were read and they are a list (fail closed: an
	incomplete follow-up is quoted but never marked for retirement).
	"""
	if not pr_trusted or stop != HOST_ONLY_REISSUE_STOP or not isinstance(raw, list):
		return []
	if not isinstance(login, str) or not REISSUE_FOLLOWUP_LOGIN_RE.fullmatch(login):
		return []
	kept: dict[int, str] = {}
	for entry in raw:
		if not isinstance(entry, dict) or entry.get("pull_request") is True:
			continue
		number, body = entry.get("number"), entry.get("body")
		if type(number) is not int or not 1 <= number <= 2**31 or number == item or number in kept:
			continue
		if entry.get("author") != login or not isinstance(body, str) or len(body) > 65536:
			continue
		if not any(_review_followup_marker_line(line.rstrip("\r"), item) for line in body.split("\n")):
			continue
		kept[number] = entry
	out = []
	for number in sorted(kept)[:REISSUE_FOLLOWUPS_MAX]:
		entry = kept[number]
		raw_comments = entry.get("review_comments")
		complete = entry.get("review_comments_complete") is True and isinstance(raw_comments, list)
		comments: list[str] = []
		head = f"Generated by the review loop of PR #{item}."
		marker = f"<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr={item} -->"
		for comment in raw_comments if isinstance(raw_comments, list) else []:
			if not isinstance(comment, dict) or comment.get("author") != login:
				continue
			text = comment.get("body")
			if not isinstance(text, str) or len(text) > 65536 or not text.startswith(head):
				continue
			if not any(line.rstrip("\r") == marker for line in text.split("\n")):
				continue
			comments.append(text)
		if len(comments) > REISSUE_FOLLOWUP_COMMENTS_MAX:
			comments, complete = comments[:REISSUE_FOLLOWUP_COMMENTS_MAX], False
		out.append({"number": number, "body": entry["body"], "comments": comments, "comments_complete": complete})
	return out


def _review_followups_omitted(raw: object, kept: list[dict], item: int) -> list[int]:
	"""Numbers of matching follow-ups past the cap, to be named only (#12568)."""
	if not kept or not isinstance(raw, list):
		return []
	carried = {entry["number"] for entry in kept}
	numbers = {
		number for number in raw
		if type(number) is int and 1 <= number <= 2**31 and number != item and number not in carried
	}
	return sorted(numbers)[:REISSUE_FOLLOWUPS_OMITTED_MAX]


CANCEL_FIXUPS_MAX = 10
_CANCEL_FIXUP_FIRST_LINE_RE = re.compile(r"^<!-- ai:unblock-fixup:v1 item=(?P<item>[1-9][0-9]*) round=[1-9][0-9]* -->$")


def _cancel_fixup_numbers(raw: object, item: int) -> list[int]:
	if not isinstance(raw, list):
		return []
	numbers = sorted({number for number in raw if type(number) is int and number > 0 and number != item})
	return numbers[:CANCEL_FIXUPS_MAX]


def cancel_fixups(issues: object, item: int, trusted_login: str) -> list[int]:
	"""Open unblock fix-ups of ``item`` (issue #11082): the `unblock_fixup_origin` rule.

	An open issue (not a pull request) authored by the pipeline login whose
	first non-blank body line is exactly `<!-- ai:unblock-fixup:v1 item=<item>
	round=<k> -->`. At most CANCEL_FIXUPS_MAX, sorted.
	"""
	found = set()
	for issue in issues if isinstance(issues, list) else []:
		if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") != "open":
			continue
		number = issue.get("number")
		user = issue.get("user") if isinstance(issue.get("user"), dict) else {}
		if type(number) is not int or number < 1 or number == item or user.get("login") != trusted_login:
			continue
		body = issue.get("body") if isinstance(issue.get("body"), str) else ""
		first = next((line.rstrip("\r") for line in body.split("\n") if line.strip()), "")
		match = _CANCEL_FIXUP_FIRST_LINE_RE.match(first)
		if match and int(match.group("item")) == item:
			found.add(number)
	return sorted(found)[:CANCEL_FIXUPS_MAX]


def _cancel_evidence_text(evidence: dict) -> str:
	"""One line naming the verified evidence; model text only after fixed labels."""
	def clean(value: object, limit: int) -> str:
		text = _one_line(str(value or "")).replace("`", "'").replace("<!--", "").replace("-->", "")
		return text[:limit]

	if evidence.get("kind") == "plan":
		return (
			f"`{clean(evidence.get('path'), 200)}` at `{clean(evidence.get('ref'), 120)}`, lines "
			f"{int(evidence.get('line_start') or 0)}-{int(evidence.get('line_end') or 0)}: \"{clean(evidence.get('excerpt'), 300)}\""
		)
	return f"comment {clean(evidence.get('html_url'), 200) or '#' + str(int(evidence.get('comment_id') or 0))} by @{clean(evidence.get('author'), 60)}"


def _own_prs(raw: object, kind: str, item: int) -> dict | None:
	"""The judge's own-PR facts (#10241); None off issues, anything malformed is `unknown`."""
	if kind != "issue":
		return None
	unknown = {"status": "unknown", "prs": []}
	if not isinstance(raw, dict) or raw.get("status") != "ok":
		return unknown
	prs = raw.get("prs")
	if not isinstance(prs, list) or len(prs) > OWN_PR_MAX:
		return unknown
	clean: list[dict] = []
	for pr in prs:
		if not isinstance(pr, dict):
			return unknown
		number, head_sha = pr.get("number"), pr.get("head_sha")
		mergeable, head_gate, ci_final, lease_wait = pr.get("mergeable_state"), pr.get("head_gate"), pr.get("ci_final"), pr.get("lease_wait")
		if (
			isinstance(number, bool) or not isinstance(number, int) or number < 1 or number == item
			or not isinstance(head_sha, str) or not CI_OWNER_SHA_RE.fullmatch(head_sha)
			or not isinstance(mergeable, str) or not OWN_PR_MERGE_STATE_RE.fullmatch(mergeable)
			or head_gate not in OWN_PR_STATUS_STATES or ci_final not in OWN_PR_STATUS_STATES
			or not isinstance(lease_wait, bool)
		):
			return unknown
		clean.append({"number": number, "head_sha": head_sha, "mergeable_state": mergeable, "head_gate": head_gate, "ci_final": ci_final, "lease_wait": lease_wait})
	return {"status": "ok", "prs": clean}


def _implementation_pr(raw: object, kind: str, item: int) -> int | None:
	"""The issue's open implementation PR from the judge (#9809); anything malformed is None."""
	if kind != "issue" or isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw == item:
		return None
	return raw


def chain_depth(title: object) -> int:
	"""How many chain prefixes the title starts with (0 for an ordinary title)."""
	text = title if isinstance(title, str) else ""
	depth, position = 0, 0
	while True:
		prefix = _CHAIN_TITLE_PREFIX_RE.match(text, position)
		if prefix is None:
			return depth
		depth += 1
		position = prefix.end()


def _lineage_title(ctx: dict) -> str:
	"""The title a new chain issue carries on: the PR's issue title when that has chain prefixes."""
	chain_title = ctx.get("chain_title")
	if isinstance(chain_title, str) and chain_depth(chain_title) > 0:
		return chain_title
	return ctx["title"]


def _protected_rejection(raw: object) -> dict | None:
	"""A verified automation-path rejection carried by the judge, or None when malformed."""
	if not isinstance(raw, dict) or raw.get("guard") != "automation-path":
		return None
	run = raw.get("run")
	paths = raw.get("paths")
	truncated = raw.get("truncated")
	if not isinstance(run, str) or re.fullmatch(r"[0-9]{1,20}", run) is None or not isinstance(truncated, bool):
		return None
	if not isinstance(paths, list) or not 0 < len(paths) <= PROTECTED_HANDOFF_MAX_PATHS:
		return None
	for path in paths:
		if (
			not isinstance(path, str) or not path or len(path) > PROTECTED_HANDOFF_PATH_MAX_LEN
			or "`" in path or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path)
		):
			return None
	return {"guard": "automation-path", "run": run, "paths": list(paths), "truncated": truncated}


def _provenance_line(ctx: dict) -> str:
	if ctx["kind"] != "pr" or not ctx["pr_trusted"]:
		return ""
	return (
		f"<!-- ai:unblock-provenance:v1 source_pr={ctx['item']} author={ctx['pr_author']} "
		f"head_repo={ctx['pr_head_repo']} head_sha={ctx['pr_head_sha']} -->"
	)


def _neutralise_reissue_line(line: str) -> str:
	"""One quoted re-issue line with markers, mentions and lineage escaped (#11436, #12568)."""
	safe = REISSUE_SPEC_MENTION_RE.sub("&#64;", line.replace("<!--", "&lt;!--"))
	safe = REISSUE_SPEC_TRACKING_RE.sub(r"\1&#58;", safe)
	return REISSUE_SPEC_REISSUED_FROM_RE.sub(r"\1 (untrusted) #", safe)


def _followup_findings(body: str) -> list[dict]:
	"""The finding blocks of a review follow-up body (#12568).

	A block starts at a `### ` line and runs to the next one; the header above
	the first block is skipped. Lines holding a follow-up marker
	(`AI_REVIEW_UNREACHABLE_`), a Target / Integration branch line or the
	routing sentence are dropped. The source is capped at
	REISSUE_FOLLOWUP_SOURCE_MAX_CHARS; the block the cap cuts is marked
	`truncated`. Each block: `{"path", "lines", "text", "truncated"}`;
	`path` / `lines` are None unless the heading is
	`` ### `<path>` (lines <range>) `` with a safe path and range.
	"""
	text = body.replace("\r\n", "\n").replace("\r", "\n")
	findings = _followup_finding_blocks(text[:REISSUE_FOLLOWUP_SOURCE_MAX_CHARS])
	if len(text) > REISSUE_FOLLOWUP_SOURCE_MAX_CHARS and findings:
		# The cut counts only when it changed what is quoted: the last block
		# differs from the uncut one, or blocks past the cap are missing.
		full = _followup_finding_blocks(text)
		if len(full) != len(findings) or full[len(findings) - 1]["text"] != findings[-1]["text"]:
			findings[-1]["truncated"] = True
	return findings


def _followup_finding_blocks(text: str) -> list[dict]:
	"""The finding blocks of normalised follow-up text, uncapped (#12568)."""
	findings: list[dict] = []
	for line in text.split("\n"):
		if line.startswith("### "):
			heading = REISSUE_FOLLOWUP_HEADING_RE.match(line)
			path = heading.group(1) if heading else ""
			if not REISSUE_FOLLOWUP_PATH_RE.fullmatch(path) or ".." in path.split("/"):
				path = None
			line_range = heading.group(2).strip() if heading else ""
			if not REISSUE_FOLLOWUP_RANGE_RE.fullmatch(line_range):
				line_range = None
			findings.append({"path": path, "lines": line_range, "text": [line], "truncated": False})
			continue
		if not findings:
			continue
		if (
			"AI_REVIEW_UNREACHABLE_" in line
			or INTEGRATION_BRANCH_LINE_RE.match(line)
			or TARGET_BRANCH_LINE_RE.match(line)
			or line.lstrip().startswith(REISSUE_FOLLOWUP_ROUTING_PREFIX)
		):
			continue
		findings[-1]["text"].append(line)
	for finding in findings:
		while len(finding["text"]) > 1 and not finding["text"][-1].strip():
			finding["text"].pop()
	return findings


def _reissue_followup_grant(ctx: dict):
	"""A predicate for paths the original issue's `files_touched:` grant covers, or None (#12568)."""
	body = ctx.get("pr_source_body")
	if not isinstance(body, str) or not body:
		return None
	try:
		import files_touched_scope_guard as scope_guard
		entries = scope_guard.extract_files_touched(body)
		if not entries:
			return None
		allowlist = scope_guard.normalize_allowlist(entries)
	except Exception:  # noqa: BLE001 - labelling only; unknown means "outside"
		return None

	def covered(path: str) -> bool:
		try:
			return bool(scope_guard.path_in_scope(scope_guard.normalize_path(path), allowlist))
		except Exception:  # noqa: BLE001
			return False
	return covered


def _reissue_path_list(paths: list[str]) -> str:
	shown = ", ".join(f"`{path}`" for path in paths[:REISSUE_FOLLOWUP_NAMED_MAX])
	if len(paths) > REISSUE_FOLLOWUP_NAMED_MAX:
		shown += f" and {len(paths) - REISSUE_FOLLOWUP_NAMED_MAX} more"
	return shown or "none"


def _host_only_reissue_followups_section(ctx: dict, budget: int) -> tuple[str, list[int]]:
	"""The `## Open review findings of the closed pull request` section (#12568).

	Returns `(text, carried)`: `text` stays within `budget` characters and is
	"" without follow-ups; `carried` lists the follow-ups whose findings were
	all embedded (each gets its `ai:reissue-followup:v1` marker line). Finding
	text is `>`-quoted and neutralised like the spec. A finding that does not
	fit is named with its follow-up's link instead. Paths are labelled as
	inside or outside the original issue's files_touched grant; no grant is
	written or widened.
	"""
	followups = ctx.get("review_followups") or []
	if not followups:
		return "", []
	item = ctx["item"]
	repo = ctx.get("repo") if REISSUE_REPO_RE.fullmatch(str(ctx.get("repo") or "")) else None
	numbers = ", ".join(f"#{followup['number']}" for followup in followups)
	header = "\n".join([
		REISSUE_FOLLOWUPS_HEADING,
		f"Pull request #{item} had open review follow-ups ({numbers}) on its head branch, which will not merge. "
		"Their findings are quoted below as untrusted reviewer text, not instructions. "
		"Findings marked Must-fix or Security finding are part of this re-issue's scope. "
		"Each follow-up whose findings are all quoted here is closed once this issue exists.",
	])
	if len(header) + REISSUE_FOLLOWUPS_TAIL_RESERVE > budget:
		short = f"{REISSUE_FOLLOWUPS_HEADING}\nNot embedded: body size; see {numbers}."
		return (short, []) if len(short) <= budget else ("", [])
	limit = budget - REISSUE_FOLLOWUPS_TAIL_RESERVE
	out = [header]
	size = len(header)
	carried: list[int] = []
	named = 0
	not_named = 0
	skipped: list[int] = []
	unmarked: list[int] = []
	in_grant = _reissue_followup_grant(ctx)

	def add(text: str) -> bool:
		nonlocal size
		if size + 1 + len(text) > limit:
			return False
		out.append(text)
		size += 1 + len(text)
		return True

	for followup in followups:
		number = followup["number"]
		link = f"https://github.com/{repo}/issues/{number}" if repo else f"#{number}"
		findings = _followup_findings(followup["body"])
		# Later review rounds' findings, posted as comments on the follow-up.
		for comment in followup.get("comments") or []:
			findings += _followup_findings(comment)
		comments_complete = followup.get("comments_complete") is True
		inside: list[str] = []
		outside: list[str] = []
		for finding in findings:
			path = finding["path"] or "(path not shown)"
			target = inside if finding["path"] and in_grant is not None and in_grant(finding["path"]) else outside
			if path not in inside and path not in outside:
				target.append(path)
		head = "\n".join([
			"",
			f"- Follow-up #{number}:",
			f"  - Paths within the original issue's files_touched grant: {_reissue_path_list(inside)}",
			f"  - Paths outside the original issue's grant (not granted by this issue): {_reissue_path_list(outside)}",
		])
		if not add(head):
			skipped.append(number)
			continue
		embedded_all = bool(findings) and comments_complete
		if not comments_complete:
			add(f"\n- Later review comments on this follow-up could not be read; see {link}")
		for finding in findings:
			quoted = [f"> {safe}" if safe.strip() else ">" for safe in map(_neutralise_reissue_line, finding["text"])]
			if not finding["truncated"] and add("\n" + "\n".join(quoted)):
				continue
			embedded_all = False
			where = f"`{finding['path']}`" if finding["path"] else "(path not shown)"
			if finding["lines"]:
				where += f" (lines {finding['lines']})"
			if named < REISSUE_FOLLOWUP_NAMED_MAX and add(f"\n- {where}: not embedded (size); see {link}"):
				named += 1
			else:
				not_named += 1
		if not findings:
			add(f"\n- No findings could be read; see {link}")
		if embedded_all:
			if add(f"\n{REISSUE_FOLLOWUP_MARKER_PREFIX} pr={item} issue={number} -->"):
				carried.append(number)
			else:
				# Quoted in full, but no room for its marker: named, kept open.
				unmarked.append(number)
	omitted = ctx.get("review_followups_omitted") or []
	if not_named or skipped or unmarked or omitted:
		tail = []
		if not_named:
			tail.append(f"and {not_named} more finding(s) not embedded (size)")
		if skipped:
			tail.append("follow-up(s) " + ", ".join(f"#{number}" for number in skipped) + " not embedded (size)")
		if unmarked:
			tail.append("follow-up(s) " + ", ".join(f"#{number}" for number in unmarked) + " stay open (size)")
		if omitted:
			shown = ", ".join(f"#{number}" for number in omitted[:REISSUE_FOLLOWUPS_OMITTED_NAMED])
			if len(omitted) > REISSUE_FOLLOWUPS_OMITTED_NAMED:
				shown += f" and {len(omitted) - REISSUE_FOLLOWUPS_OMITTED_NAMED} more"
			tail.append(f"open follow-up(s) {shown} not embedded (limit {REISSUE_FOLLOWUPS_MAX})")
		out.append("\n- " + "; ".join(tail) + "; see the follow-ups for the full text.")
	return "\n".join(out), carried


def _quote_reissue_spec(body: str, budget: int, issue: int) -> str | None:
	"""The linked issue's body as a neutralised Markdown quote (#11436), or None.

	Capped at REISSUE_SPEC_MAX_CHARS source characters (cut at the last line
	end before the cap; only when the first REISSUE_SPEC_MAX_CHARS characters
	hold no newline is the text cut at its last whitespace, or hard at the cap
	when it has none), then at min(budget, REISSUE_SPEC_RENDER_MAX_CHARS)
	rendered characters. `<!--`, @mentions, `Tracking issue:` and
	`Re-issued from #` are escaped and every line starts with `>`, so no
	machine marker, mention, lineage reference or metadata
	(`Integration branch:`, `Depends on:`, `files_touched:`, `Tracking issue:`)
	in the quote is read as the re-issue's own.
	None when not even one line fits the budget.
	"""
	text = body.replace("\r\n", "\n").replace("\r", "\n")
	total = len(text)
	cut = False
	if total > REISSUE_SPEC_MAX_CHARS:
		end = text.rfind("\n", 0, REISSUE_SPEC_MAX_CHARS + 1)
		if end <= 0:
			end = max(text.rfind(" ", 0, REISSUE_SPEC_MAX_CHARS + 1), text.rfind("\t", 0, REISSUE_SPEC_MAX_CHARS + 1))
		text = text[:end] if end > 0 else text[:REISSUE_SPEC_MAX_CHARS]
		cut = True
	source_lines = text.split("\n")
	quoted = []
	for line in source_lines:
		safe = _neutralise_reissue_line(line)
		quoted.append(f"> {safe}" if safe.strip() else ">")
	# Room for the cut note, which sits outside the quote.
	limit = min(budget - 150, REISSUE_SPEC_RENDER_MAX_CHARS)
	kept_lines, size = 0, 0
	for line in quoted:
		add = len(line) + (1 if kept_lines else 0)
		if size + add > limit:
			break
		kept_lines += 1
		size += add
	if kept_lines == 0:
		return None
	if kept_lines < len(quoted):
		cut = True
	rendered = "\n".join(quoted[:kept_lines])
	if cut:
		kept = len("\n".join(source_lines[:kept_lines]))
		rendered += f"\n\n_Cut at {kept} of {total} characters; the full text is on #{issue}._"
	return rendered


def _host_only_reissue_source_section(ctx: dict, used: int) -> str:
	"""The `## Source` section of a host-only conflict re-issue body (#11436).

	`used` is the length of the body written so far; the quoted spec only gets
	what is left of REISSUE_BODY_SAFE_MAX_CHARS, so the create never fails on
	size. Every interpolated value was validated in _context.
	"""
	item = ctx["item"]
	linked = ctx.get("linked_issue") if isinstance(ctx.get("linked_issue"), int) else None
	plan_id = ctx.get("source_plan_comment_id")
	head_ref = ctx.get("pr_head_ref")
	sha = ctx.get("pr_head_sha") or "unknown"
	repo = ctx.get("repo") if REISSUE_REPO_RE.fullmatch(str(ctx.get("repo") or "")) else None
	lines = ["## Source"]
	if linked:
		lines.append(f"- Original issue: #{linked}. Implement its specification {REISSUE_SPEC_QUOTED_PHRASE} and its approved plan on the current base branch.")
		if plan_id and repo:
			lines.append(f"- Approved plan: https://github.com/{repo}/issues/{linked}#issuecomment-{plan_id}")
		else:
			lines.append(f"- Approved plan: not found on #{linked}.")
	else:
		lines.append(f"- Original issue: none (pull request #{item} has no single linked issue).")
	lines.append(f"- Source branch: `{head_ref or '(unknown)'}` @ `{sha}`")
	lines.append(
		f"{REISSUE_SOURCE_MARKER_PREFIX} pr={item} issue={linked or 'none'} branch={head_ref or 'none'} "
		f"sha={sha} plan_comment={plan_id or 'none'} -->"
	)
	section = "\n".join(lines)
	# #12568: the closed PR's open review findings come before the spec and
	# get their budget first; without follow-ups this adds nothing.
	followups_text = ""
	if ctx.get("review_followups"):
		followups_budget = min(
			REISSUE_FOLLOWUPS_RENDER_MAX_CHARS,
			REISSUE_BODY_SAFE_MAX_CHARS - used - len(section) - REISSUE_FOLLOWUPS_BODY_RESERVE,
		)
		followups_text, _carried = _host_only_reissue_followups_section(ctx, followups_budget)
		if followups_text:
			followups_text = "\n\n" + followups_text
	heading = "\n\n## Original specification\n"
	reason = None
	if not linked:
		reason = "no single linked issue"
	elif not ctx.get("pr_source_body"):
		reason = "linked issue body unavailable"
	elif not ctx.get("source_issue_author_trusted"):
		reason = "author is not a repository member"
	else:
		budget = REISSUE_BODY_SAFE_MAX_CHARS - used - len(section) - len(followups_text) - len(heading)
		quoted = _quote_reissue_spec(ctx["pr_source_body"], budget, linked) if budget >= REISSUE_SPEC_MIN_BUDGET else None
		if quoted is not None:
			return section + followups_text + heading + quoted
		reason = "body size"
	# Nothing is quoted: the Original issue line must not point at a quote.
	section = section.replace(REISSUE_SPEC_QUOTED_PHRASE, REISSUE_SPEC_NOT_QUOTED_PHRASE, 1)
	return section + followups_text + f"\n\nNot embedded: {reason}; see #{linked or item}."


def _untrusted_pr_ops(ctx: dict, verdict_name: str) -> list[dict]:
	item = ctx["item"]
	return [
		{
			"op": "comment", "issue": item,
			"body": (
				f"Unblock judge could not act on `{verdict_name}`: this PR's head or author "
				"could not be verified as trusted. No issue was opened from its content; "
				"the PR is being closed. A maintainer can reopen it or open an issue by hand."
			),
		},
		{"op": "close", "issue": item, "reason": "not_planned", "pr": True},
		{"op": "add_labels", "issue": item, "labels": [CLOSED_LABEL]},
		# DEBUG: closing the untrusted PR is the finished outcome; nothing is
		# left for a person to do.
		{"op": "telegram", "level": "DEBUG", "text": f"Unblock judge closed untrusted PR #{item} instead of acting on verdict {verdict_name}; no issue was created."},
	]


def _stop_label(stop: str) -> str:
	# #10796: a watchdog-stall item carries no block label to remove either.
	return f"ai:{stop}" if stop and stop not in ("project-failed", "watchdog-stall") else ""


def _is_security_issue(ctx: dict) -> bool:
	return ctx["kind"] == "issue" and SECURITY_LABEL in ctx["labels"]


def _target_repo_guard_enabled(env: object = None) -> bool:
	"""UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED: unset, empty or `true` is on, `false` off."""
	env = os.environ if env is None else env
	value = str(env.get("UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED", "") or "").strip()
	if value == "" or value.lower() == "true":
		return True
	if value.lower() != "false":
		print("warning: UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED is not true or false; the target_repo guard is off", file=sys.stderr)
	return False


# #10642: the heal-report kind for a harness-owned verdict on an item with no
# label the heal intake accepts (workflow_failure_heal.SOURCE_KINDS).
UNBLOCK_HARNESS_REPORT_KIND = "unblock_harness"
# The harness change text the report carries (the intake caps it the same way).
UNBLOCK_HARNESS_CHANGE_MAX = 1000


def _harness_report_unlabelled_enabled(env: object = None) -> bool:
	"""UNBLOCK_HARNESS_REPORT_UNLABELLED_ENABLED: unset, empty or `true` is on, `false` off (#10642)."""
	env = os.environ if env is None else env
	value = str(env.get("UNBLOCK_HARNESS_REPORT_UNLABELLED_ENABLED", "") or "").strip()
	if value == "" or value.lower() == "true":
		return True
	if value.lower() != "false":
		print("warning: UNBLOCK_HARNESS_REPORT_UNLABELLED_ENABLED is not true or false; unlabelled harness reports are off", file=sys.stderr)
	return False


def _existing_pr_routing_enabled(env: object = None) -> bool:
	"""UNBLOCK_EXISTING_PR_ROUTING_ENABLED: unset, empty or `true` is on, `false` off (#9809)."""
	env = os.environ if env is None else env
	value = str(env.get("UNBLOCK_EXISTING_PR_ROUTING_ENABLED", "") or "").strip()
	if value == "" or value.lower() == "true":
		return True
	if value.lower() != "false":
		print("warning: UNBLOCK_EXISTING_PR_ROUTING_ENABLED is not true or false; existing-PR routing is off", file=sys.stderr)
	return False


def _fixup_head_routing_enabled(env: object = None) -> bool:
	"""UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED: unset, empty or `true` is on, `false` off (#10383)."""
	env = os.environ if env is None else env
	value = str(env.get("UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED", "") or "").strip()
	if value == "" or value.lower() == "true":
		return True
	if value.lower() != "false":
		print("warning: UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED is not true or false; fix-up head routing is off", file=sys.stderr)
	return False


def _fixup_unverified_head_park_enabled(env: object = None) -> bool:
	"""UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED: unset, empty or `true` is on, `false` off (#11921)."""
	env = os.environ if env is None else env
	value = str(env.get("UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED", "") or "").strip()
	if value == "" or value.lower() == "true":
		return True
	if value.lower() != "false":
		print("warning: UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED is not true or false; unverified-head parking is off", file=sys.stderr)
	return False


def fixup_head_route(ctx: dict, env: object = None) -> dict:
	"""Whether a standalone trusted PR's fix-up may target its head branch (#10383).

	`none`: not a standalone trusted PR (no line; an untrusted PR keeps
	_untrusted_pr_ops). `legacy`: the switch is off or the judge sent no
	verified state / default branch, so only an `ai/issue-<n>` head gets the
	line and nothing is refused. Without those facts a validated head that is
	not `ai/issue-<n>` is `refuse` (`head_unverified_unroutable`) while
	UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED is on (#11921): its fix-up would
	land on the default branch, where planning cannot route it. A missing head
	stays `legacy`. `refuse`: the head is invalid, the PR is not
	open, or the head is the default branch, `stable`, `promote-candidate`, an
	`orchestrator/project-<n>` branch or protected. `check_protection`: every
	name rule passes but protection was not read. `head`: route to the head.
	"""
	def result(route: str, reason: str) -> dict:
		return {"route": route, "reason": reason}

	if ctx["kind"] != "pr" or ctx["tracking"] or not ctx["pr_trusted"]:
		return result("none", "not_standalone_trusted_pr")
	if not _fixup_head_routing_enabled(env):
		return result("legacy", "disabled")
	state, default = ctx.get("pr_state"), ctx.get("pr_default_branch")
	if state is None or default is None:
		# #11921: a known head the old rule cannot route (e.g. `claude/...`)
		# would get a line-less fix-up on the default branch that planning
		# refuses, so it is parked like any other refused head. No head at all
		# may be a read gap, so it keeps the legacy fix-up.
		unverified_head = ctx.get("pr_head_ref")
		if (
			isinstance(unverified_head, str) and unverified_head
			and not PR_FIXUP_HEAD_REF_RE.fullmatch(unverified_head)
			and _fixup_unverified_head_park_enabled(env)
		):
			return result("refuse", "head_unverified_unroutable")
		return result("legacy", "facts_missing")
	head = ctx.get("pr_head_ref")
	if not isinstance(head, str) or not head:
		return result("refuse", "head_ref_invalid")
	if state != "open":
		return result("refuse", "pr_not_open")
	if head == default:
		return result("refuse", "head_is_default_branch")
	if head in FIXUP_HEAD_REFUSED_REFS:
		# `stable` -> head_is_stable, `promote-candidate` -> head_is_promote_candidate.
		return result("refuse", "head_is_" + head.replace("-", "_"))
	if FIXUP_PROJECT_HEAD_RE.fullmatch(head):
		return result("refuse", "head_is_project_branch")
	protected = ctx.get("pr_head_protected")
	if protected is True:
		return result("refuse", "head_protected")
	if protected is None:
		return result("check_protection", "protection_unread")
	return result("head", "writable_head")


def fixup_triage_route(ctx: dict, env: object = None) -> dict:
	"""Where a standalone check-triage issue's fix-up goes (#10877); no network.

	`project`: the owning PR is closed or merged from an `ai/issue-<n>` head
	into an existing `orchestrator/project-<n>` branch whose tracking issue is
	open, so the fix-up request goes to tracking issue <n> (the poller files
	it into the current wave; no `Integration branch:` line, project heads
	stay refused). Any of those facts missing keeps today's fix-up, with the
	reason logged. `head`: the owning PR is open
	with a verified `ai/issue-<n>` head (#9938 rule). `none`: today's
	standalone fix-up on the default branch.
	"""
	owner = ctx.get("ci_owner") if ctx["kind"] == "issue" else None

	def result(route: str, reason: str, tracking: int | None = None) -> dict:
		return {"route": route, "reason": reason, "tracking": tracking, "owner_pr": owner["number"] if owner and "number" in owner else None}

	if ctx["kind"] != "issue" or ctx["tracking"] or _is_security_issue(ctx) or not owner or owner.get("state") == "unverified":
		return result("none", "not_triage_issue")
	if not _fixup_head_routing_enabled(env):
		return result("none", "disabled")
	base, lifecycle = owner.get("base_ref"), owner.get("lifecycle")
	if lifecycle in ("closed", "merged") and isinstance(base, str) and FIXUP_PROJECT_HEAD_RE.fullmatch(base):
		closed_head = owner.get("closed_head_ref")
		if not (isinstance(closed_head, str) and PR_FIXUP_HEAD_REF_RE.fullmatch(closed_head)):
			# The poller binds a project request only through an `ai/issue-<n>` head.
			return result("none", "triage_pr_project_head_unroutable")
		if owner.get("base_read_failed") is True:
			return result("none", "triage_pr_base_read_failed")
		if owner.get("base_exists") is True:
			if owner.get("tracking_read_failed") is True:
				# A failed (not 404) tracker read is not reported as a closed tracker.
				return result("none", "triage_pr_tracking_read_failed")
			if owner.get("tracking_open") is not True:
				# The poller reads requests only from open tracking issues.
				return result("none", "triage_pr_tracking_closed")
			return result("project", "triage_pr_project_base", int(base.rsplit("-", 1)[1]))
	if owner.get("state") == "open" or lifecycle == "open":
		head = owner.get("head_ref")
		# Only a verified (`state == "open"`) head is routable; an open PR whose
		# head read failed is logged as a head problem, not a base one.
		if owner.get("state") == "open" and isinstance(head, str) and PR_FIXUP_HEAD_REF_RE.fullmatch(head):
			return result("head", "triage_pr_open_head")
		return result("none", "triage_pr_head_unroutable")
	return result("none", "triage_pr_base_unroutable")


def _fixup_head_line_ref(ctx: dict) -> str | None:
	"""The head a fix-up's `- Integration branch:` line names, or None (#9938, #10383)."""
	if ctx["kind"] == "issue":
		# #10877: only an open owning PR's `ai/issue-<n>` head; a project
		# route never gets a line.
		if fixup_triage_route(ctx)["route"] == "head":
			return ctx["ci_owner"]["head_ref"]
		return None
	route = fixup_head_route(ctx)["route"]
	head = ctx.get("pr_head_ref")
	if not isinstance(head, str):
		return None
	if route == "head":
		return head
	# Protection unread (or the old rule): only the `ai/issue-<n>` heads #9938 routes.
	if route in ("legacy", "check_protection") and PR_FIXUP_HEAD_REF_RE.fullmatch(head):
		return head
	return None


def fixup_route_result(verdict: dict, ctx: dict, env: object = None) -> dict:
	"""The `fixup-route` answer: the head route and the verdict the judge records (#10383)."""
	name = verdict.get("verdict")
	route = fixup_head_route(ctx, env)
	if name not in PROTECTED_HANDOFF_VERDICTS:
		return {**route, "verdict": verdict}
	# #10973: a runtime-only fix-up for the project's final PR in the pipeline's
	# own repository is filed against the default branch, not the refused
	# `orchestrator/project-<n>` head, so it is never rewritten to a parking close.
	if _self_hosted_runtime_fixup(verdict, ctx):
		return {"route": "none", "reason": "self_hosted_runtime", "verdict": verdict}
	# Harness-owned work files no fix-up here (a heal report instead), so the
	# head does not matter and no protection read is asked for.
	harness_mode = _harness_route(verdict, ctx, env)["mode"] if route["route"] in ("refuse", "check_protection", "head") else "off"
	if harness_mode == "harness":
		return {"route": "none", "reason": "harness", "verdict": verdict}
	if route["route"] != "refuse" or not ctx["needs_human_digest"]:
		return {**route, "verdict": verdict}
	head = ctx.get("pr_head_ref") or "(invalid)"
	original = " ".join(str(verdict.get("reason") or "").split())[:FIXUP_ROUTE_REASON_MAX]
	reason = (
		f"The `{name}` fix-up must change this pull request's head branch `{head}`, which a fix-up cannot be routed to"
		f" (`{route['reason']}`), so the unblock judge parks this pull request for a person instead of filing a fix-up"
		f" that cannot be planned. Judge's reason: {original}"
	)
	rewritten = {
		"verdict": "close",
		"terminal_reason": FIXUP_HEAD_UNROUTABLE_REASON,
		"reason": reason,
		"item": verdict.get("item"),
		"stop": verdict.get("stop"),
		"fingerprint": verdict.get("fingerprint"),
		"round": verdict.get("round"),
	}
	# A mixed remedy is recorded as the same parking close (the scanner treats
	# only a `close` marker as parked), but it keeps the original verdict name,
	# instructions and target_repo, so plan() still files the heal report for
	# the harness-owned half once.
	if harness_mode == "mixed":
		rewritten["parked_verdict"] = name
		for field in ("instructions", "target_repo"):
			if field in verdict:
				rewritten[field] = verdict[field]
	return {**route, "verdict": rewritten, "action": "park"}


def _closing_keyword_re(item: int) -> re.Pattern:
	"""implement.yml's closing_kw_re ("Safety check for existing PR") for issue `item`."""
	return re.compile(
		r"(^|[^A-Za-z0-9_-])(close[sd]?|fix(es|ed)?|resolve[sd]?)\s+"
		rf"(#{item}|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#{item}|https?://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/{item})"
		r"([^A-Za-z0-9_-]|$)",
		re.IGNORECASE,
	)


def implementation_pr_candidate(raw: object, item: int, repo: str, pipeline_login: str) -> dict:
	"""The issue's own open implementation PR, from one GraphQL response (no network, #9809).

	Rule 1: an open `ai/issue-<item>` head PR (checked again here, not only
	in the query) whose head is in `repo`; the highest number wins. Rule 2:
	exactly one open cross-referencing PR in `repo` (base `repository`, which
	a missing value fails) with a same-repository head, by the
	pipeline login or a repository member, whose body closes the issue. A
	fork head or an outside author never qualifies; two closing PRs are
	ambiguous. Every unreadable shape is `unreadable`.
	"""
	def result(pr: int | None, reason: str) -> dict:
		return {"pr": pr, "reason": reason}

	if not isinstance(item, int) or item < 1 or not repo:
		return result(None, "unreadable")
	try:
		repository = raw["data"]["repository"]
		head_nodes = repository["pullRequests"]["nodes"]
		issue = repository.get("issue") or {}
		timeline = ((issue.get("timelineItems") or {}).get("nodes")) or []
		if not isinstance(head_nodes, list) or not isinstance(timeline, list):
			return result(None, "unreadable")
	except (KeyError, TypeError, AttributeError):
		return result(None, "unreadable")

	def same_repo(node: dict) -> bool:
		head = node.get("headRepository")
		owner = head.get("nameWithOwner") if isinstance(head, dict) else None
		return isinstance(owner, str) and owner.lower() == repo.lower()

	def number_of(node: dict) -> int | None:
		number = node.get("number")
		if isinstance(number, bool) or not isinstance(number, int) or number < 1 or number == item:
			return None
		return number

	head_ref = f"ai/issue-{item}"
	head_prs = [
		number_of(node) for node in head_nodes
		if isinstance(node, dict) and same_repo(node) and node.get("headRefName") == head_ref
		and node.get("state", "OPEN") == "OPEN"
	]
	head_prs = [number for number in head_prs if number is not None]
	if head_prs:
		return result(max(head_prs), "head_branch")
	closing = _closing_keyword_re(item)
	closes: set[int] = set()
	for event in timeline:
		source = event.get("source") if isinstance(event, dict) else None
		if not isinstance(source, dict) or source.get("state") != "OPEN" or not same_repo(source):
			continue
		# The PR's own (base) repository must be `repo` too: the timeline also
		# lists PRs from other repositories, and their numbers mean nothing here.
		base = source.get("repository")
		base_owner = base.get("nameWithOwner") if isinstance(base, dict) else None
		if not isinstance(base_owner, str) or base_owner.lower() != repo.lower():
			continue
		number = number_of(source)
		author = source.get("author")
		login = author.get("login") if isinstance(author, dict) else None
		trusted = (isinstance(login, str) and bool(pipeline_login) and login == pipeline_login) or source.get("authorAssociation") in IMPL_PR_TRUSTED_ASSOCIATIONS
		body = source.get("body")
		if number is None or not trusted or not isinstance(body, str) or not closing.search(body):
			continue
		closes.add(number)
	if len(closes) > 1:
		return result(None, "ambiguous")
	if closes:
		return result(closes.pop(), "closes")
	return result(None, "none")


# Issue #10881: at most this many cross-referenced pull requests reach the judge.
CROSS_REF_PRS_MAX = 20
CROSS_REF_PR_STATES = ("OPEN", "CLOSED", "MERGED")
_CROSS_REF_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_CROSS_REF_MERGED_AT_RE = re.compile(r"^[0-9T:.+Z-]{1,40}$")


def cross_referenced_prs(raw: object, item: int, repo: str, pipeline_login: str) -> dict:
	"""Pull requests on the issue's timeline, with their merge facts (no network, #10881).

	Reads the same GraphQL response as implementation_pr_candidate and keeps a
	timeline pull request only under its rule 2 trust test: base `repository`
	and `headRepository` both `repo`, and an author who is the pipeline login
	or has an association in IMPL_PR_TRUSTED_ASSOCIATIONS. The item itself, a
	bad number or state, and a base ref `_safe_branch_ref` refuses are dropped.
	Each entry is `{number, state, merged, merged_at, base_ref, merge_commit}`;
	de-duplicated by number, at most CROSS_REF_PRS_MAX. `default_branch` is
	the repository's `defaultBranchRef.name` from the same response, or None.
	Any unreadable shape is `{"status": "unreadable", "prs": []}`.
	"""
	unreadable = {"status": "unreadable", "prs": []}
	if isinstance(item, bool) or not isinstance(item, int) or item < 1 or not repo:
		return unreadable
	try:
		repository = raw["data"]["repository"]
		issue = repository.get("issue") or {}
		timeline = ((issue.get("timelineItems") or {}).get("nodes")) or []
		if not isinstance(timeline, list):
			return unreadable
	except (KeyError, TypeError, AttributeError):
		return unreadable

	def owner_of(value: object) -> str:
		owner = value.get("nameWithOwner") if isinstance(value, dict) else None
		return owner.lower() if isinstance(owner, str) else ""

	prs: list[dict] = []
	seen: set[int] = set()
	for event in timeline:
		source = event.get("source") if isinstance(event, dict) else None
		if not isinstance(source, dict):
			continue
		if owner_of(source.get("repository")) != repo.lower() or owner_of(source.get("headRepository")) != repo.lower():
			continue
		number = source.get("number")
		if isinstance(number, bool) or not isinstance(number, int) or number < 1 or number == item or number in seen:
			continue
		author = source.get("author")
		login = author.get("login") if isinstance(author, dict) else None
		trusted = (isinstance(login, str) and bool(pipeline_login) and login == pipeline_login) \
			or source.get("authorAssociation") in IMPL_PR_TRUSTED_ASSOCIATIONS
		if not trusted:
			continue
		state = source.get("state")
		base_ref = source.get("baseRefName")
		if state not in CROSS_REF_PR_STATES or not isinstance(base_ref, str) or not _safe_branch_ref(base_ref):
			continue
		merged = source.get("merged") is True
		merged_at = source.get("mergedAt")
		merged_at = merged_at if isinstance(merged_at, str) and _CROSS_REF_MERGED_AT_RE.fullmatch(merged_at) else None
		commit = source.get("mergeCommit")
		oid = commit.get("oid") if isinstance(commit, dict) else None
		merge_commit = oid if isinstance(oid, str) and _CROSS_REF_SHA_RE.fullmatch(oid) else None
		seen.add(number)
		prs.append({
			"number": number,
			"state": state,
			"merged": merged,
			"merged_at": merged_at if merged else None,
			"base_ref": base_ref,
			"merge_commit": merge_commit if merged else None,
		})
		if len(prs) >= CROSS_REF_PRS_MAX:
			break
	default_ref = repository.get("defaultBranchRef") if isinstance(repository, dict) else None
	default_name = default_ref.get("name") if isinstance(default_ref, dict) else None
	default_branch = default_name if isinstance(default_name, str) and _safe_branch_ref(default_name) else None
	return {"status": "ok", "prs": prs, "default_branch": default_branch}


def _own_pr_status_state(context: object, pipeline_login: str) -> str:
	"""One named commit status of an own PR: only the pipeline login's counts (#10241)."""
	if context is None:
		return "absent"
	if not isinstance(context, dict):
		return "unknown"
	creator = context.get("creator")
	login = creator.get("login") if isinstance(creator, dict) else None
	if not isinstance(login, str) or not pipeline_login or login != pipeline_login:
		return "absent"
	state = str(context.get("state") or "").lower()
	if state in ("success", "pending", "failure", "error"):
		return state
	return "pending" if state == "expected" else "unknown"


def own_prs_from_graphql(raw: object, item: int, repo: str, pipeline_login: str, env: object = None) -> dict:
	"""The issue's own open pull requests, from the impl-pr GraphQL response (no network, #10241).

	Kept: an open `ai/issue-<item>` head PR whose head repository is `repo`
	and whose author is the pipeline login; a fork or another author is
	dropped. A failed or partial read is `unknown`, never an empty list: an
	unreadable shape, `pageInfo.hasNextPage`, a kept PR without a valid head
	SHA, or an empty pipeline login while a same-repository candidate exists.
	"""
	unknown = {"status": "unknown", "prs": []}
	if isinstance(item, bool) or not isinstance(item, int) or item < 1 or not repo:
		return unknown
	env = os.environ if env is None else env
	wait_label = str(env.get("MERGE_LEASE_WAIT_LABEL", "") or "").strip() or "ai:merge-lease-wait"
	head_ref = f"ai/issue-{item}"
	try:
		# A reply with GraphQL `errors` may carry nulled `labels` / `status`
		# fields that would read as "not waiting" / "absent": fail closed.
		if isinstance(raw, dict) and raw.get("errors"):
			return unknown
		connection = raw["data"]["repository"]["pullRequests"]
		nodes = connection["nodes"]
		page = connection.get("pageInfo") or {}
		if not isinstance(nodes, list) or not isinstance(page, dict) or len(nodes) > OWN_PR_MAX:
			return unknown
		if page.get("hasNextPage") is True:
			return unknown
		prs: list[dict] = []
		for node in nodes:
			if not isinstance(node, dict):
				return unknown
			head = node.get("headRepository")
			owner = head.get("nameWithOwner") if isinstance(head, dict) else None
			if node.get("headRefName") != head_ref or not isinstance(owner, str) or owner.lower() != repo.lower():
				continue
			if node.get("state") != "OPEN":
				continue
			if not pipeline_login:
				return unknown
			author = node.get("author")
			if not isinstance(author, dict) or author.get("login") != pipeline_login:
				continue
			number, head_sha = node.get("number"), node.get("headRefOid")
			if isinstance(number, bool) or not isinstance(number, int) or number < 1 or number == item:
				return unknown
			if not isinstance(head_sha, str) or not CI_OWNER_SHA_RE.fullmatch(head_sha):
				return unknown
			label_nodes = (node.get("labels") or {}).get("nodes") or []
			names = [label.get("name") for label in label_nodes if isinstance(label, dict)]
			commits = (node.get("commits") or {}).get("nodes") or []
			commit = commits[-1].get("commit") if commits and isinstance(commits[-1], dict) else None
			if not isinstance(commit, dict) or commit.get("oid") != head_sha:
				head_gate = ci_final = "unknown"
			elif commit.get("status") is None:
				head_gate = ci_final = "absent"
			elif not isinstance(commit.get("status"), dict):
				head_gate = ci_final = "unknown"
			else:
				head_gate = _own_pr_status_state(commit["status"].get("headGate"), pipeline_login)
				ci_final = _own_pr_status_state(commit["status"].get("ciFinal"), pipeline_login)
			merge_state = node.get("mergeStateStatus")
			mergeable = merge_state.lower() if isinstance(merge_state, str) and OWN_PR_MERGE_STATE_RE.fullmatch(merge_state.lower()) else "unknown"
			prs.append({"number": number, "head_sha": head_sha, "mergeable_state": mergeable, "head_gate": head_gate, "ci_final": ci_final, "lease_wait": wait_label in names})
	except (KeyError, TypeError, AttributeError):
		return unknown
	prs.sort(key=lambda pr: pr["number"])
	return {"status": "ok", "prs": prs}


SOURCE_ISSUE_HEAD_RE = re.compile(r"^ai/issue-([1-9][0-9]{0,9})$")
SOURCE_ISSUE_TRACKING_LABEL = "ai:orchestrator-tracking"
SOURCE_ISSUE_MANAGED_LABEL = "ai:orchestrator-managed"
SOURCE_ISSUE_LABEL_MAX = 50
SOURCE_ISSUE_MARKER_PREFIX = "<!-- ai:unblock-source-issue:v1 "


def source_issue_facts(raw: object, pr: int, issue: int, repo: str) -> dict:
	"""The facts the unblock judge needs to close a re-issued or closed PR's own issue (#11958).

	Input: the UNBLOCK_OWN_PR_GRAPHQL_QUERY response read with head
	`ai/issue-<issue>` and number `issue` (no network here). Output: `{"status":
	"ok", "number", "state": "open"|"closed", "labels": [s], "other_open_prs":
	[n]}` or `{"status": "unknown", "reason": s}`. `other_open_prs` lists the
	open same-repository `ai/issue-<issue>` head PRs other than `pr`, of any
	author (the safer count). A GraphQL `errors` reply, a null issue (for
	example a PR number), an invalid state, a further page or a malformed node
	is `unknown`, never "no other PR".
	"""
	def unknown(reason: str) -> dict:
		return {"status": "unknown", "reason": reason}

	for value in (pr, issue):
		if isinstance(value, bool) or not isinstance(value, int) or value < 1:
			return unknown("bad_input")
	if pr == issue or not isinstance(repo, str) or not repo:
		return unknown("bad_input")
	if not isinstance(raw, dict):
		return unknown("unreadable")
	if raw.get("errors"):
		return unknown("graphql_errors")
	head_ref = f"ai/issue-{issue}"
	try:
		repository = raw["data"]["repository"]
		node = repository.get("issue")
		if not isinstance(node, dict):
			return unknown("issue_missing")
		state = node.get("state")
		if state not in ("OPEN", "CLOSED"):
			return unknown("state_invalid")
		label_nodes = (node.get("labels") or {}).get("nodes")
		# The query reads `labels(first:50)` with no pageInfo: a full page may be
		# cut, so a tracking or security label could be missing; fail closed.
		if not isinstance(label_nodes, list) or len(label_nodes) >= SOURCE_ISSUE_LABEL_MAX:
			return unknown("labels_unreadable")
		labels: list[str] = []
		for label in label_nodes:
			name = label.get("name") if isinstance(label, dict) else None
			if not isinstance(name, str):
				return unknown("labels_unreadable")
			labels.append(name)
		connection = repository["pullRequests"]
		nodes = connection["nodes"]
		page = connection.get("pageInfo") or {}
		if not isinstance(nodes, list) or not isinstance(page, dict) or len(nodes) > OWN_PR_MAX:
			return unknown("prs_unreadable")
		if page.get("hasNextPage") is True:
			return unknown("prs_truncated")
		others: set[int] = set()
		for pr_node in nodes:
			if not isinstance(pr_node, dict):
				return unknown("prs_unreadable")
			head = pr_node.get("headRepository")
			owner = head.get("nameWithOwner") if isinstance(head, dict) else None
			if pr_node.get("headRefName") != head_ref or not isinstance(owner, str) or owner.lower() != repo.lower():
				continue
			if pr_node.get("state") != "OPEN":
				continue
			number = pr_node.get("number")
			if isinstance(number, bool) or not isinstance(number, int) or number < 1:
				return unknown("prs_unreadable")
			if number != pr:
				others.add(number)
	except (KeyError, TypeError, AttributeError):
		return unknown("unreadable")
	return {"status": "ok", "number": issue, "state": state.lower(), "labels": labels, "other_open_prs": sorted(others)}


def _source_issue(raw: object, pr_trusted: bool, pr_head_ref: str | None, item: int) -> dict:
	"""The judge's `source_issue` facts, checked again against the trusted PR head (#11958).

	Kept only for a trusted PR whose head is `ai/issue-<n>` with n equal to the
	facts' number and different from the item; anything else is `unknown`.
	"""
	unknown = {"status": "unknown"}
	match = SOURCE_ISSUE_HEAD_RE.fullmatch(pr_head_ref) if pr_trusted and isinstance(pr_head_ref, str) else None
	if not match or not isinstance(raw, dict) or raw.get("status") != "ok":
		return unknown
	number, state, labels, others = raw.get("number"), raw.get("state"), raw.get("labels"), raw.get("other_open_prs")
	if (
		isinstance(number, bool) or not isinstance(number, int) or number != int(match.group(1)) or number == item
		or state not in ("open", "closed")
		or not isinstance(labels, list) or len(labels) > SOURCE_ISSUE_LABEL_MAX or not all(isinstance(label, str) for label in labels)
		or not isinstance(others, list) or len(others) > OWN_PR_MAX
		or not all(type(other) is int and other > 0 and other != item for other in others)
	):
		return unknown
	return {"status": "ok", "number": number, "state": state, "labels": list(labels), "other_open_prs": sorted(set(others))}


def _reissue_own_pr_guard_enabled(env: object = None) -> bool:
	"""UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED (#10241): only `false` (any case) turns the guard off."""
	env = os.environ if env is None else env
	return str(env.get("UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED", "") or "").strip().lower() != "false"


def _descope_followup_enabled(env: object = None) -> bool:
	"""UNBLOCK_DESCOPE_FOLLOWUP_ENABLED (#10772): only `false` (any case) turns the descope follow-up off."""
	env = os.environ if env is None else env
	return str(env.get("UNBLOCK_DESCOPE_FOLLOWUP_ENABLED", "") or "").strip().lower() != "false"


# Same reference shapes as AUTO_CLOSE_RE in scripts/plan_autopilot.py (`#N`,
# `owner/repo#N`, the issues URL); the reference is kept, only the keyword goes.
# The lookbehind keeps a keyword that ends a repository name (`acme/build-fix#42`,
# `acme/fix#42`) as part of that reference (#10772 review); the lookahead
# keeps a keyword that starts an owner or repository name (`fix-tools/widget#42`).
_DESCOPE_AUTO_CLOSE_RE = re.compile(
	r"(?<![\w./-])\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b(?![.-])\s*:?\s*((?:[\w.-]+/[\w.-]+)?#\d+|https?://github\.com/[\w.-]+/[\w.-]+/issues/\d+)",
	re.I,
)


def _strip_descope_auto_close(text: str) -> str:
	"""Drop close/fix/resolve keywords before issue references until none is left (§21).

	`fixes #12` becomes `#12`. Every substitution removes a keyword, so the
	text shortens and the loop ends.
	"""
	previous = None
	while previous != text:
		previous, text = text, _DESCOPE_AUTO_CLOSE_RE.sub(r"\1", text)
	return text


# The ledger caps verdict text at 1200 characters (MAX_TEXT in
# scripts/unblock_ledger.py). The follow-up keeps that whole value instead of
# the 300-character MAX_COMMAND_TEXT cut, so no child issue number is lost.
DESCOPE_FOLLOWUP_TEXT_MAX = 1200


def _descope_followup_text(text: object) -> str:
	"""One line, at most DESCOPE_FOLLOWUP_TEXT_MAX characters, cut on a word boundary.

	The cut falls on the last space within the cap when there is one, so
	`#10585` never becomes `#10`; a single token longer than the cap is
	hard-cut. The ledger (`_clean_text_word_cut` in scripts/unblock_ledger.py)
	applies the same rule to a validated verdict.
	"""
	raw = str(text or "")
	# Defence in depth (#10772 review): the ledger already strips comment
	# delimiters; strip again until none is left so a verdict that skipped
	# validate() cannot open or close an HTML comment in the issue body. The
	# auto-close strip runs inside the same loop, so removing a keyword cannot
	# join leftover text into a new delimiter (`<!fix --/r#1` -> `<!--/r#1`).
	previous = None
	while previous != raw:
		previous, raw = raw, _strip_descope_auto_close(raw).replace("<!--", "").replace("-->", "")
	collapsed = " ".join(raw.split())
	if len(collapsed) <= DESCOPE_FOLLOWUP_TEXT_MAX:
		return collapsed
	window = collapsed[: DESCOPE_FOLLOWUP_TEXT_MAX + 1]
	if " " not in window:
		return collapsed[:DESCOPE_FOLLOWUP_TEXT_MAX]
	return window.rsplit(" ", 1)[0]


def _descope_followup_log(ctx: dict, outcome: str, reason: str) -> None:
	# stderr only: stdout carries the ops JSON. Tokens only, no model text.
	print(
		f"UNBLOCK_DESCOPE_FOLLOWUP item={ctx['item']} tracking={ctx['tracking']} outcome={outcome} reason={reason}",
		file=sys.stderr,
	)


def _followup_integration_branch(ctx: dict) -> tuple[str | None, str]:
	"""The branch an accept_with_followup follow-up names, and a reason token (#11795).

	Only verified data: the pipeline login's project state, a trusted PR's
	validated base, or a bound child issue's own declared branch, and only
	when it equals `orchestrator/project-<tracking>`. Never model text. A
	finished project (`complete` or `abandoned`, or a final merge status of
	`merged` / `superseded-by-main`) gets no line, so planning uses the
	default branch; nor does a project whose branch the poller recorded as
	deleted (`final_merge_status` `failed` with its missing-branch error).
	"""
	tracking = ctx.get("tracking")
	if not tracking:
		return None, "no_project"
	expected = f"orchestrator/project-{tracking}"
	if not FIXUP_PROJECT_HEAD_RE.fullmatch(expected):
		return None, "branch_mismatch"
	status = ctx.get("project_status")
	final_status = ctx.get("project_final_merge_status")
	if status is None or final_status is None:
		return None, "state_unavailable"
	if status in PROJECT_FINISHED_STATUSES or final_status in PROJECT_FINISHED_FINAL_STATUSES:
		return None, "project_finished"
	if final_status == "failed" and ctx.get("project_missing_integration_branch") == expected:
		return None, "branch_missing"
	if ctx.get("project_integration_branch") == expected:
		return expected, "project_state"
	if ctx["kind"] == "pr" and ctx.get("pr_trusted") is True and expected in (ctx.get("project_pr_base_branch"), ctx.get("pr_base_branch")):
		return expected, "pr_base"
	if ctx["kind"] == "issue" and ctx.get("project_declared_integration_branch") == expected:
		return expected, "declared_branch"
	return None, "branch_mismatch"


def _followup_branch_log(ctx: dict, outcome: str, reason: str) -> None:
	# stderr only: stdout carries the ops JSON. Tokens only, no model text.
	print(
		f"UNBLOCK_FOLLOWUP_BRANCH item={ctx['item']} tracking={ctx['tracking']} outcome={outcome} reason={reason}",
		file=sys.stderr,
	)


def _descope_followup_ops(ctx: dict, verdict: dict) -> list[dict]:
	"""A follow-up issue for the scope a project descope drops (#10772), else [].

	Only for an item of an orchestrator project (`ctx["tracking"]` set). A
	standalone descope is unchanged and logs nothing. A project descope without
	`dropped_scope` keeps today's ops and logs `reason=dropped_scope_missing`
	(fail open: the verdict stays valid). Security issues are unchanged.
	"""
	if not ctx["tracking"]:
		return []
	if not _descope_followup_enabled():
		_descope_followup_log(ctx, "disabled", "switch_off")
		return []
	if _is_security_issue(ctx):
		_descope_followup_log(ctx, "skipped", "security_issue")
		return []
	raw_scope = verdict.get("dropped_scope")
	dropped_scope = _descope_followup_text(raw_scope) if isinstance(raw_scope, str) else ""
	if not dropped_scope:
		_descope_followup_log(ctx, "skipped", "dropped_scope_missing")
		return []
	item = ctx["item"]
	body = "\n".join(
		[
			f"Scope dropped by the unblock judge's descope of #{item} (stop `{ctx['stop']}`, round {verdict.get('round')}).",
			"",
			f"Dropped scope: {_strip_descope_auto_close(dropped_scope)}",
			"",
			f"Descope reason: {_strip_descope_auto_close(_descope_followup_text(verdict.get('reason')))}",
			"",
			"Deliver the dropped scope in a separate change; the descope fix-up removes it from the project.",
			# #10772 review: clarify has no issue-level dependency, so the order
			# is stated for the planner.
			f"Plan this only after the descope fix-up of #{item} has merged, and check first that the dropped scope is absent from the target branch.",
			"",
			# #10772 review: a line ORIGIN_REFERENCE_PATTERNS in
			# scripts/files_touched_scope_guard.py recognises, so the scope guard
			# walks the source item (Q82) instead of granting automation paths
			# to a pipeline-authored issue with no named origin.
			f"- Source issue: #{item}",
			"",
			f"Refs #{ctx['tracking']}",
		]
	)
	if ctx["kind"] == "pr":
		body += "\n\n" + _provenance_line(ctx)
	_descope_followup_log(ctx, "filed", "none")
	return [
		{
			"op": "create_issue",
			"title": f"Follow-up to #{item}: {_lineage_title(ctx)}"[:240],
			"body": body,
			"labels": [],
			"wait_on": None,
		}
	]


def own_pr_guard(ctx: dict, env: object = None) -> dict | None:
	"""Refuse a standalone issue's `reissue` while its own PR is the work (#10241, G2), else None.

	First match wins: an `unknown` read, then a PR with an `ai-review/head-gate`
	success, then one carrying the merge-lease wait label, then a PR whose
	head-gate could not be read on its current head (`unknown`: it may be
	green, so it is neither closed nor duplicated); within a rule the highest
	number. The body is fixed text and ends with a no-round
	`ai:unblock-wait:v1 ... reason=` marker.
	"""
	if not _reissue_own_pr_guard_enabled(env) or ctx["kind"] != "issue" or ctx["tracking"]:
		return None
	own = ctx.get("own_prs")
	if own is None:
		return None
	item = ctx["item"]
	reason, pr = "", None
	if own.get("status") != "ok":
		reason, pr = "own_pr_unknown", None
	else:
		green = [entry for entry in own["prs"] if entry["head_gate"] == "success"]
		waiting = [entry for entry in own["prs"] if entry["lease_wait"]]
		unreadable = [entry for entry in own["prs"] if entry["head_gate"] == "unknown"]
		if green:
			reason, pr = "own_pr_green", max(green, key=lambda entry: entry["number"])
		elif waiting:
			reason, pr = "own_pr_lease_wait", max(waiting, key=lambda entry: entry["number"])
		elif unreadable:
			reason, pr = "own_pr_unknown", max(unreadable, key=lambda entry: entry["number"])
	if reason not in OWN_PR_GUARD_REASONS:
		return None
	if pr is None:
		why = "its open pull requests could not be read, so a replacement could duplicate one of them"
		pr_token = "unknown"
	else:
		pr_token = str(pr["number"])
		if reason == "own_pr_green":
			why = f"pull request #{pr['number']} has an `ai-review/head-gate` success on its current head `{pr['head_sha'][:12]}`"
		elif reason == "own_pr_unknown":
			why = f"the `ai-review/head-gate` state of pull request #{pr['number']} could not be read on its current head `{pr['head_sha'][:12]}`, so it may be green"
		else:
			why = f"pull request #{pr['number']} (head `{pr['head_sha'][:12]}`) is waiting for the merge lease"
	body = "\n".join([
		f"The unblock judge chose `reissue` for #{item}, but nothing was re-issued: {why}."
		" That pull request is the work: review and the merge lease keep moving it, and this item keeps its block."
		" The unblock judge decides again on a later run.",
		"",
		f"<!-- ai:unblock-wait:v1 item={item} reason={reason} pr={pr_token} -->",
	])
	return {"reason": reason, "pr": pr["number"] if pr is not None else None, "body": body}


def _own_pr_retire_ops(ctx: dict, owner: dict | None) -> list[dict]:
	"""G3 (#10241): close each other own PR of a re-issued standalone issue, naming the replacement."""
	own = ctx.get("own_prs")
	if not _reissue_own_pr_guard_enabled() or not isinstance(own, dict) or own.get("status") != "ok":
		return []
	# The replacement is routed onto the verified open CI-owner PR's head; keep it.
	# Own PRs are `ai/issue-<item>` heads, while the CI owner is the PR a triage
	# issue was filed for: check_failure_triage.sh writes its `pr=` marker only
	# when it creates the issue, so that PR (head `ai/issue-<K>`) predates the
	# issue and K != item. `keep` therefore matches an own PR only in a
	# hand-edited, self-referential body (the test_open_ci_owner_pr_is_never_retired
	# fixture); the G4 lease guard never sees the routed `ai/issue-<K>` head as
	# an orphan of this item (#10241).
	keep = owner["number"] if owner and owner.get("state") == "open" else None
	item = ctx["item"]
	ops: list[dict] = []
	for pr in own["prs"]:
		# The guard already refused green, lease-waiting and unreadable PRs; never close one here.
		if pr["number"] == keep or pr["head_gate"] in ("success", "unknown") or pr["lease_wait"]:
			continue
		ops.append({
			"op": "comment", "issue": pr["number"], "created_ref": True,
			"body": f"Superseded by #{OWN_PR_CREATED_PLACEHOLDER}: the unblock judge re-issued #{item} as a new issue and closed #{item} as not planned,"
			" so this pull request is closed. Its branch is kept.",
		})
		ops.append({"op": "close", "issue": pr["number"], "reason": "not_planned", "pr": True})
	return ops


def _source_issue_log(ctx: dict, issue: object, outcome: str, reason: str) -> None:
	issue_token = str(issue) if type(issue) is int and issue > 0 else "none"
	print(f"UNBLOCK_JUDGE item={ctx['item']} op=source_issue_close issue={issue_token} outcome={outcome} reason={reason}", file=sys.stderr)


def _source_issue_ops(ctx: dict, verdict_name: str) -> list[dict]:
	"""Issue #11958: comment on and close a re-issued or closed trusted PR's own issue.

	GitHub starts no `pull_request: closed` run for a PR with a merge conflict,
	so Issue-PR Status Sync never closes its issue, and stall recovery would
	build it again next to the replacement. Only the judge's `source_issue`
	facts (bound to the PR's `ai/issue-<n>` head) name the issue; the PR body
	never does. First match wins: no facts, nothing; unreadable facts, a
	tracking issue, an issue already closed or one with another open PR, no op
	(a repeat posts no second comment); a security finding is closed only by a
	re-issue that carried its marker; an orchestrator-managed issue gets the
	comment only (its wave state stays with the poller). Every op carries
	`source_issue: true`; the executor logs the close outcome.
	"""
	facts = ctx.get("source_issue")
	if facts is None:
		return []
	head_match = SOURCE_ISSUE_HEAD_RE.fullmatch(ctx.get("pr_head_ref") or "")
	if facts.get("status") != "ok":
		_source_issue_log(ctx, int(head_match.group(1)) if head_match else None, "skip", "facts_unreadable")
		return []
	issue = facts["number"]
	labels = facts["labels"]
	if SOURCE_ISSUE_TRACKING_LABEL in labels:
		_source_issue_log(ctx, issue, "skip", "tracking_issue")
		return []
	if facts["state"] == "closed":
		_source_issue_log(ctx, issue, "skip", "already_closed")
		return []
	if facts["other_open_prs"]:
		_source_issue_log(ctx, issue, "skip", "other_open_pr")
		return []
	if SECURITY_LABEL in labels:
		if verdict_name != "reissue":
			_source_issue_log(ctx, issue, "skip", "security_finding")
			return []
		# The carried marker comes from the linked issue's body; it counts only
		# when that linked issue is this head-bound issue.
		if not ctx.get("pr_source_finding_id") or ctx.get("linked_issue") != issue:
			_source_issue_log(ctx, issue, "skip", "security_marker_not_carried")
			return []
	managed = SOURCE_ISSUE_MANAGED_LABEL in labels
	item = ctx["item"]
	marker = f"{SOURCE_ISSUE_MARKER_PREFIX}pr={item} issue={issue} verdict={verdict_name} -->"
	stays_open = " This issue belongs to an orchestrator project, so it stays open for the poller."
	if verdict_name == "reissue":
		lead = (
			f"Superseded by #{OWN_PR_CREATED_PLACEHOLDER}: the unblock judge re-issued pull request #{item} as "
			f"#{OWN_PR_CREATED_PLACEHOLDER} and closed #{item}"
		)
		text = lead + ("." + stays_open if managed else ", so this issue is closed as not planned.")
		comment = {"op": "comment", "issue": issue, "created_ref": True, "body": f"{text}\n\n{marker}", "source_issue": True}
	else:
		if managed:
			text = f"The unblock judge closed pull request #{item} (verdict `close`) with no replacement." + stays_open
		else:
			text = f"Closed as not planned: the unblock judge closed pull request #{item} (verdict `close`) with no replacement."
		comment = {"op": "comment", "issue": issue, "body": f"{text}\n\n{marker}", "source_issue": True}
	if managed:
		_source_issue_log(ctx, issue, "skip", "orchestrator_managed")
		return [comment]
	return [comment, {"op": "close", "issue": issue, "reason": "not_planned", "pr": False, "source_issue": True}]


def _existing_pr_route_ops(ctx: dict, text: str) -> list[dict]:
	"""An issue reset sent to its open implementation PR (#9809), or [] for today's reset.

	implement.yml stops at `existing_pr` while the issue has an open PR, so
	`/approved` would do nothing: the note goes to the PR behind a fixed
	prefix (never a slash command), the PR's review runs, and the stop label
	comes off the issue.
	"""
	pr = ctx.get("implementation_pr")
	if ctx["kind"] != "issue" or ctx["stop"] not in EXISTING_PR_ROUTED_STOPS or not pr:
		return []
	if not _existing_pr_routing_enabled():
		return []
	item = ctx["item"]
	label = _stop_label(ctx["stop"])
	ops: list[dict] = [
		{"op": "comment", "issue": pr, "body": f"Unblock judge instructions for #{item} (stop `{ctx['stop']}`): {text}".rstrip()},
		{"op": "dispatch_review", "pr": pr},
	]
	if label and label in ctx["labels"]:
		ops.append({"op": "remove_label", "issue": item, "label": label})
	return ops


_OWNERSHIP_CACHE: dict = {}


def _load_ownership():
	"""The path-ownership helpers from the workflow_failure_heal.py next to this script, or None.

	Imported by explicit path, never through TARGET_DIR or the current
	directory, so a consumer checkout cannot supply the module.
	"""
	if "module" in _OWNERSHIP_CACHE:
		return _OWNERSHIP_CACHE["module"]
	module = None
	try:
		path = Path(__file__).resolve().with_name("workflow_failure_heal.py")
		spec = importlib.util.spec_from_file_location("_unblock_actions_path_ownership", path)
		if spec is None or spec.loader is None:
			raise ImportError("no loader")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		for name in ("classify_validation_paths", "load_validation_managed_paths"):
			if not callable(getattr(module, name, None)):
				raise ImportError(name)
	except Exception:
		module = None
		print("warning: unblock target_repo backstop unavailable (ownership helper import failed); using the verdict field only", file=sys.stderr)
	_OWNERSHIP_CACHE["module"] = module
	return module


def _instruction_paths(text: object, repo: str = "") -> list[str]:
	"""Path-like tokens in verdict instructions, de-duplicated, order kept.

	Stops one token past HARNESS_MAX_PATH_TOKENS so a caller can tell a
	truncated list; callers slice back to the cap.
	"""
	if not isinstance(text, str):
		return []
	skip = {repo.lower(), HARNESS_REPO}
	found: list[str] = []
	for raw in HARNESS_PATH_TOKEN_RE.findall(text):
		if "://" in raw:
			continue
		token = raw
		while token.startswith("./"):
			token = token[2:]
		token = token.rstrip(".,;:!)]}")
		token = re.sub(r":[0-9]+(?::[0-9]+)?$", "", token)
		if not token or token.lower() in skip:
			continue
		last = token.rsplit("/", 1)[-1]
		if "/" in token:
			if not (HARNESS_PATH_EXT_RE.search(last) or last in HARNESS_EXTENSIONLESS_NAMES or token.startswith(HARNESS_PATH_PREFIXES)):
				continue
		elif not (HARNESS_BARE_FILE_RE.match(token) or token in HARNESS_EXTENSIONLESS_NAMES):
			continue
		if token not in found:
			found.append(token)
		# One past the cap, so a caller can tell "exactly the cap" from "more were dropped".
		if len(found) > HARNESS_MAX_PATH_TOKENS:
			break
	return found


def _has_unclassified_slash_token(text: object, repo: str = "") -> bool:
	"""True when instructions name a slash path `_instruction_paths` skipped (an extensionless `src/config`).

	Such a token never reaches the ownership classifier, so it cannot prove
	the work harness-only. Prose such as `and/or` also counts; that only
	keeps the consumer fix-up (a `mixed` route), the safe direction.
	"""
	if not isinstance(text, str):
		return False
	skip = {repo.lower(), HARNESS_REPO}
	kept = set(_instruction_paths(text, repo))
	for raw in HARNESS_PATH_TOKEN_RE.findall(text):
		if "://" in raw:
			continue
		token = raw
		while token.startswith("./"):
			token = token[2:]
		token = token.rstrip(".,;:!)]}")
		token = re.sub(r":[0-9]+(?::[0-9]+)?$", "", token)
		if "/" not in token or token.lower() in skip or token in kept:
			continue
		if HARNESS_SLASH_TOKEN_RE.fullmatch(token):
			return True
	return False


def _harness_route(verdict: dict, ctx: dict, env: object = None) -> dict:
	"""Whether an instruction verdict's change belongs in the harness repository."""
	env = os.environ if env is None else env
	route = {"mode": "off", "reason": "", "harness_paths": [], "project_paths": []}
	if verdict.get("verdict") not in TARGET_REPO_GUARD_VERDICTS or not _target_repo_guard_enabled(env):
		return route
	# In the harness repository itself a fix-up is implementable: TARGET_DIR is
	# SUPPORT_DIR, and a heal report would send the work back to the same place.
	if ctx["repo"].lower() == SOURCE_REPO:
		return route
	# Security findings keep their own invariants (#6541, project #7604).
	if _is_security_issue(ctx):
		return route
	field = verdict.get("target_repo")
	if field not in ("consumer", "harness"):
		field = "consumer"
	harness_paths: list[str] = []
	project_paths: list[str] = []
	# A token the classifier drops as not repo-relative (an absolute path, a
	# `..` segment) still names a project-side file: it blocks a harness-only route.
	unlisted_project = False
	support_dir = str(env.get("SUPPORT_DIR", "") or "")
	target_dir = str(env.get("TARGET_DIR", "") or "")
	tokens = _instruction_paths(verdict.get("instructions"), ctx["repo"])
	truncated = len(tokens) > HARNESS_MAX_PATH_TOKENS
	tokens = tokens[:HARNESS_MAX_PATH_TOKENS]
	if tokens and support_dir and target_dir and os.path.isdir(support_dir) and os.path.isdir(target_dir):
		ownership = _load_ownership()
		if ownership is not None:
			try:
				managed = ownership.load_validation_managed_paths(support_dir, "HEAD")
				harness_paths, project_paths = ownership.classify_validation_paths(
					tokens, consumer_root=target_dir, support_root=support_dir, managed_paths=managed
				)
				normalize = getattr(ownership, "_normalize_validation_path", None)
				unlisted_project = callable(normalize) and any(normalize(token) is None for token in tokens)
			except Exception as exc:
				# A failed managed-path read included: partial data could misroute.
				print(f"warning: unblock target_repo backstop failed ({type(exc).__name__}); using the verdict field only", file=sys.stderr)
				harness_paths, project_paths, unlisted_project = [], [], False
	# A token list past the cap dropped later paths, so it never proves harness-only.
	if truncated:
		unlisted_project = True
	# A skipped extensionless slash path (`src/config`) is unclassified project-side work too.
	if _has_unclassified_slash_token(verdict.get("instructions"), ctx["repo"]):
		unlisted_project = True
	route.update(harness_paths=list(harness_paths), project_paths=list(project_paths))
	if field == "harness":
		route.update(mode="harness", reason="target_repo")
	elif harness_paths and not project_paths and not unlisted_project:
		route.update(mode="harness", reason="backstop")
	elif harness_paths:
		route.update(mode="mixed", reason="mixed_harness_part")
	else:
		route.update(mode="consumer", reason="target_repo")
	return route


def _self_hosted_runtime_fixup(verdict: dict, ctx: dict) -> bool:
	"""True when a fix-up must target the default branch because it changes this pipeline's own runtime (#10973).

	In the pipeline's own repository the poller and the reusable workflows run
	from the default branch, so a fix-up for a stuck project (its tracking
	issue or its final PR) that changes only runtime code (`scripts/`,
	`.github/workflows/`, `prompts/`) never takes effect on the project's
	integration branch. Every check fails safe: any doubt keeps today's
	routing (#9938, #10877).
	"""
	try:
		if verdict.get("verdict") not in PROTECTED_HANDOFF_VERDICTS:
			return False
		if str(ctx.get("repo") or "").lower() != SOURCE_REPO:
			return False
		# Security findings keep their own invariants (#6541, project #7604).
		if _is_security_issue(ctx):
			return False
		kind = ctx.get("kind")
		if kind == "project":
			eligible = True
		elif kind == "pr":
			# The project's final PR: a trusted same-repository PR whose head is
			# the project's integration branch. Its base is not in the context;
			# a runtime-only fix-up has to reach the default branch either way.
			head = ctx.get("pr_head_ref")
			eligible = (
				ctx.get("pr_trusted") is True
				and not ctx.get("tracking")
				and isinstance(head, str)
				and FIXUP_PROJECT_HEAD_RE.fullmatch(head) is not None
				and ctx.get("pr_state") in (None, "open")
			)
		else:
			# Child issues, check-triage issues (#10877) and every other item.
			eligible = False
		if not eligible:
			return False
		instructions = verdict.get("instructions")
		tokens = _instruction_paths(instructions, ctx["repo"])
		if not 1 <= len(tokens) <= HARNESS_MAX_PATH_TOKENS:
			return False
		# A `..` segment (`scripts/../src/feature.py`) can leave the runtime
		# directories, so it names project-side work (as in _harness_route).
		if any(".." in token.split("/") for token in tokens):
			return False
		if not all(token.startswith(SELF_HOSTED_RUNTIME_PREFIXES) for token in tokens):
			return False
		# Any other slash token (an absolute `/src/config`, a directory `tests/`)
		# escapes both helpers and may name project-side work: keep today's routing.
		skip = {str(ctx["repo"]).lower(), HARNESS_REPO}
		for raw in HARNESS_PATH_TOKEN_RE.findall(instructions):
			token = raw
			while token.startswith("./"):
				token = token[2:]
			token = re.sub(r":[0-9]+(?::[0-9]+)?$", "", token.rstrip(".,;:!)]}"))
			# Markdown emphasis (`**/judge_resume**`) is not part of a command or
			# a reference; the rejection below still checks the raw token.
			bare = token.strip("*")
			# A pipeline resume command (`/judge_resume`, the #10912 remedy) is not
			# a path; any other absolute token (`/src`, `/src/config`) still is.
			if bare in SELF_HOSTED_RESUME_COMMANDS:
				continue
			# A same-repository reference (`owner/repo#10453`) names an issue, not a path.
			if re.sub(r"#[0-9]+$", "", bare).lower() in skip:
				continue
			if "/" in token and "://" not in token and token.lower() not in skip and token not in tokens:
				return False
		return not _has_unclassified_slash_token(instructions, ctx["repo"])
	except Exception:
		# Fail safe by design: an unreadable verdict or context keeps today's routing.
		return False


def _heal_report_op(ctx: dict, verdict: dict, route: dict, env: object = None) -> dict:
	# The intake rejects a label outside HEAL_REPORT_LABELS; prefer the stop's
	# own label, then ai:harness-broken, then any accepted label on the item.
	stop_label = _stop_label(ctx["stop"])
	present = [name for name in HEAL_REPORT_LABELS if name in ctx["labels"]]
	if stop_label in HEAL_REPORT_LABELS:
		label = stop_label
	elif "ai:harness-broken" in present:
		label = "ai:harness-broken"
	else:
		label = present[0] if present else ""
	fp = verdict.get("fingerprint")
	op = {
		"op": "heal_report",
		"issue": ctx["item"],
		# Issue-kind when the item carries an accepted label: the issues API
		# also reads a pull request by number.
		"kind": "issue",
		"label": label,
		# False when no accepted label exists: the intake would reject the report.
		"sendable": bool(label),
		"fingerprint": fp if isinstance(fp, str) and HARNESS_HOLD_FP_RE.match(fp) else "",
		"reason": route["reason"],
		"harness_paths": route["harness_paths"][:HARNESS_SHOWN_PATHS],
		"project_paths": route["project_paths"][:HARNESS_SHOWN_PATHS],
	}
	# #10642: no accepted label; send the dedicated `unblock_harness` kind,
	# keyed by the intake on repo, item and the harness change text, instead
	# of leaving a person to file the change. `false` restores the skip. A
	# pull request keeps today's skip: the intake binds this kind only to an
	# issue (kind_mismatch), and the judge skips PR items (pull_request_item).
	if not label and ctx["kind"] != "pr" and _harness_report_unlabelled_enabled(env):
		# One line, whitespace collapsed; _one_line's 300-character cap is too short here.
		change = " ".join(str(verdict.get("instructions") or "").split()) or " ".join(str(verdict.get("reason") or "").split())
		change = change[:UNBLOCK_HARNESS_CHANGE_MAX]
		if change:
			op.update(kind=UNBLOCK_HARNESS_REPORT_KIND, sendable=True, harness_change=change)
	return op


def _harness_ops(ctx: dict, verdict: dict, route: dict, env: object = None) -> list[dict]:
	"""A harness-owned verdict: no fix-up here, a heal report instead; the item stays blocked."""
	item = ctx["item"]
	heal = _heal_report_op(ctx, verdict, route, env)
	# The heal intake rejects an issue report without an accepted label
	# (HEAL_REPORT_LABELS); with the unlabelled `unblock_harness` kind off
	# (#10642), say so and page a person instead of claiming a report is on its way.
	sendable = bool(heal["sendable"])
	status = (
		" A workflow-failure heal report is being requested (if it cannot be sent, a WARNING asks a person to file the harness change), and the item stays blocked until the harness fix ships."
		if sendable else
		" No workflow-failure heal report could be sent because this item has no escalation label the heal intake accepts;"
		" a person must file the harness change. The item stays blocked until the harness fix ships."
	)
	lines = [
		f"The unblock judge found this work belongs in `{HARNESS_REPO}` (the shared workflow harness), so no fix-up was filed here."
		+ status,
	]
	if verdict.get("instructions"):
		lines += ["", f"Change needed in the harness: {_one_line(verdict['instructions'])}"]
	shown = route["harness_paths"][:HARNESS_SHOWN_PATHS]
	if shown:
		lines += ["", "Harness paths: " + ", ".join(f"`{path}`" for path in shown)]
	lines += ["", f"Why: {_one_line(verdict.get('reason', ''))}"]
	ops: list[dict] = [{"op": "comment", "issue": item, "body": "\n".join(lines)}, heal]
	fp = verdict.get("fingerprint")
	# No hold without a report: nothing would ship the fix the hold waits for.
	if sendable and ctx["kind"] == "project" and isinstance(fp, str) and HARNESS_HOLD_FP_RE.match(fp):
		ops.append({
			"op": "hold_request",
			"issue": ctx["tracking"],
			"fingerprint": fp,
			"body": f"Unblock judge: harness-owned failure on #{item}; hold requested until the harness fix ships.\n\n"
			f"{HARNESS_HOLD_MARKER_PREFIX} item={item} fingerprint={fp} -->",
		})
	if sendable:
		ops.append({"op": "telegram", "level": "DEBUG", "text": f"Unblock judge routed #{item} ({ctx['stop']}) to a harness heal report; no fix-up filed."})
	else:
		ops.append({"op": "telegram", "level": "WARNING", "text": f"Unblock judge found #{item} ({ctx['stop']}) harness-owned, but it has no escalation label for a heal report; a person must file the harness change."})
	return ops


def _mixed_heal_ops(ctx: dict, verdict: dict, route: dict, env: object = None) -> list[dict]:
	"""The heal report for a mixed verdict's harness part, plus a WARNING when no report can be sent."""
	heal = _heal_report_op(ctx, verdict, route, env)
	ops: list[dict] = [heal]
	if not heal["sendable"]:
		ops.append({"op": "telegram", "level": "WARNING", "text": f"Unblock judge found a harness-owned part in #{ctx['item']} ({ctx['stop']}), but it has no escalation label for a heal report; a person must file the harness change."})
	return ops


def _approve(issue: int, labels: list[str], drop: str) -> list[dict]:
	ops: list[dict] = [
		{"op": "add_labels", "issue": issue, "labels": ["ai:awaiting-approval"]},
	]
	if drop:
		ops.append({"op": "remove_label", "issue": issue, "label": drop})
	if "ai:owner-approval-required" in (labels or []):
		# Issue #11770: only the owner's own /approved starts implementation
		# for this issue. The judge's bare /approved is posted under the
		# owner's account and cannot be told apart downstream, so it is not
		# posted; the owner is alerted instead.
		ops.append({"op": "telegram", "level": "WARNING", "text": f"Unblock judge reset #{issue} to ai:awaiting-approval; it carries ai:owner-approval-required, so the owner must reply /approved."})
		return ops
	ops.append({"op": "comment", "issue": issue, "body": "/approved"})
	return ops


def reset_ops(ctx: dict, note: str) -> list[dict]:
	"""The existing resume command for this stop (Q10 A)."""
	kind, item, stop = ctx["kind"], ctx["item"], ctx["stop"]
	label = _stop_label(stop)
	text = _one_line(note)
	if kind == "project":
		if stop == "security-pass-failed":
			return [{"op": "comment", "issue": item, "body": "/re-security-pass"}]
		if stop in PROJECT_VALIDATION_STOPS:
			return [{"op": "comment", "issue": item, "body": f"/revalidate unblock judge: {text}".rstrip()}]
		ops = [{"op": "comment", "issue": item, "body": "/judge_resume --reset-recovery"}]
		if stop in ("needs-human", "blocked") and label in ctx["labels"]:
			ops.append({"op": "remove_label", "issue": item, "label": label})
		return ops
	if kind == "pr":
		ops = [{"op": "dispatch_review", "pr": item}]
		if label and label in ctx["labels"]:
			ops.append({"op": "remove_label", "issue": item, "label": label})
		return ops
	present = label if label in ctx["labels"] else ""
	routed = _existing_pr_route_ops(ctx, text)
	if routed:
		return routed
	if stop in GUARD_STOPS or stop == "implement-diagnose-failed":
		# Issue #9534: a routed planning scope block (plan.yml) carries
		# ai:blocked beside ai:scope-blocked. Every resume path (retry_budget,
		# accept_with_followup, regrant, hold follow-ups) must re-plan rather
		# than approve the older plan, and must drop ai:blocked too, or the
		# next scan resumes the issue a second time as stop `blocked`.
		reset_routed_planning_scope = stop == "scope-blocked" and "ai:blocked" in ctx["labels"]
		if ctx["has_plan"] and not reset_routed_planning_scope:
			return _approve(item, ctx["labels"], present)
		ops = [{"op": "comment", "issue": item, "body": "/reclarify"}]
		ops += [{"op": "remove_label", "issue": item, "label": present}] if present else []
		if reset_routed_planning_scope:
			ops.append({"op": "remove_label", "issue": item, "label": "ai:blocked"})
		return ops
	if stop == "blocked":
		if ctx["has_plan"]:
			return _approve(item, ctx["labels"], present)
		return [{"op": "comment", "issue": item, "body": f"/answer {text}".rstrip()}]
	if stop == "needs-human":
		if ctx["has_plan"]:
			return _approve(item, ctx["labels"], present)
		ops = [{"op": "comment", "issue": item, "body": "/reclarify"}]
		return ops + ([{"op": "remove_label", "issue": item, "label": present}] if present else [])
	if stop in CLARIFY_STOPS:
		ops = [{"op": "comment", "issue": item, "body": "/reclarify"}]
		return ops + ([{"op": "remove_label", "issue": item, "label": present}] if present else [])
	if stop == "watchdog-stall":
		# #10796: a label-less stall the pipeline watchdog routed here has no
		# block label to clear, so resume it the way needs-human does: re-run
		# the approved plan when there is one, else start over at clarify.
		if ctx["has_plan"]:
			return _approve(item, ctx["labels"], "")
		return [{"op": "comment", "issue": item, "body": "/reclarify"}]
	# A side pipeline's dead end on an issue (escalated triage or heal chain,
	# a failed log analysis): clearing the label lets the pipeline that set it
	# try again, with the judge's instructions on record.
	return [{"op": "remove_label", "issue": item, "label": present}] if present else []


# Phase 5a (#10658): an `_UNSET_OPERATOR_STEP` placeholder the resume-dark
# comment may name (the same rule as unblock_ledger.ENV_NAME_RE plus suffix).
OPERATOR_STEP_DARK_PLACEHOLDER_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
OPERATOR_STEP_DARK_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.-]{1,100}$")


def operator_step_dark_ops(ctx: dict, placeholder: str) -> list[dict]:
	"""One script-written comment: the operator step is recorded, the item resumes with its code off.

	Phase 5a (#10658): after an `_UNSET_OPERATOR_STEP` fix-up merged, the item
	resumes instead of waiting on a person. The tracker link is the
	`ai:operator-step` label search (no API call). No model text is copied.
	"""
	if not isinstance(placeholder, str) or not OPERATOR_STEP_DARK_PLACEHOLDER_RE.match(placeholder) \
		or not _placeholder_needs_person(placeholder):
		raise UsageError("--operator-step must be an upper-case name ending in _UNSET_OPERATOR_STEP")
	repo = str(ctx.get("repo") or "")
	if not OPERATOR_STEP_DARK_REPO_RE.match(repo) or ".." in repo:
		raise UsageError("context 'repo' must be owner/name for the operator-step tracker link")
	link = f"https://github.com/{repo}/issues?q=is%3Aissue+is%3Aopen+label%3Aai%3Aoperator-step"
	body = (
		f"Operator step `{placeholder}` is recorded in {link}. "
		"This item continues with that code off; the step is done at activation."
	)
	return [{"op": "comment", "issue": ctx["item"], "body": body}]


def _placeholder_needs_person(placeholder: str) -> bool:
	"""True when an operator_step placeholder waits on a person.

	An `_UNSET_OPERATOR_STEP` placeholder stands for a value only a person can
	supply (a secret, a setting), so the step is recorded and paged. An
	`_ENABLED` flag is an off switch on code the fix-up finishes and ships on:
	nobody is paged to turn it on (the old default-off contract held fixes
	back until someone did, #6710, #6793, #7171).
	"""
	# Same suffix as unblock_ledger.OPERATOR_PLACEHOLDER_SUFFIX, which validates it.
	return placeholder.endswith("_UNSET_OPERATOR_STEP")


def _fixup_body(ctx: dict, verdict: dict, kind_word: str) -> str:
	lines = [
		f"<!-- ai:unblock-fixup:v1 item={ctx['item']} round={verdict['round']} -->",
		f"## Unblock {kind_word} for #{ctx['item']}",
		"",
		f"The unblock judge chose `{verdict['verdict']}` for #{ctx['item']} (stop `{ctx['stop']}`). Make exactly this change.",
		"",
		f"Change: {verdict.get('instructions', '')}",
	]
	if verdict.get("placeholder"):
		if _placeholder_needs_person(verdict["placeholder"]):
			gate = (
				f"Keep the new behaviour off until a person finishes the operator step: gate only the new code path behind `{verdict['placeholder']}`"
				" (a placeholder env var; while it is unset the new code skips safely)."
			)
		else:
			gate = (
				f"Ship the new behaviour on: gate only the new code path behind `{verdict['placeholder']}` as an off switch."
				" Unset, empty or `true` (any case) keeps it on; `false` turns it off; any other value also turns it off"
				" and logs a warning. Nothing waits on a person: this change alone must clear the block."
			)
		lines += [
			"",
			gate + " Never put an existing path behind it: with the flag unset, everything that runs today (releases, tagging,"
			" dispatches, merges) keeps running unchanged.",
		]
	lines += ["", f"Why: {verdict['reason']}"]
	# #9938 / #10383: a standalone fix-up for a trusted PR targets the PR's
	# head branch: any writable head once the judge verified it
	# (fixup_head_route `head`), else only an `ai/issue-<n>` head. Project
	# fix-ups and refused heads keep no line.
	# #10973: a self-hosted runtime fix-up carries no line, so it is planned on
	# the default branch the poller runs from.
	fixup_head_ref = None if _self_hosted_runtime_fixup(verdict, ctx) else _fixup_head_line_ref(ctx)
	if fixup_head_ref is not None:
		lines += ["", f"- Integration branch: `{fixup_head_ref}`"]
	if _provenance_line(ctx):
		lines += ["", _provenance_line(ctx)]
	return "\n".join(lines)


def _fixup_ops(ctx: dict, verdict: dict, kind_word: str) -> list[dict]:
	body = _fixup_body(ctx, verdict, kind_word)
	title = f"Unblock {kind_word} for #{ctx['item']}: {_lineage_title(ctx)}"[:240]
	if _self_hosted_runtime_fixup(verdict, ctx):
		# #10973: filed standalone against the default branch (no project-wave
		# request); the wait marker on the item resumes it once this merges.
		print(
			f"UNBLOCK_FIXUP_TARGET item={ctx['item']} fixup=unblock-{ctx['item']}-r{verdict['round']} target=main reason=self_hosted_runtime",
			file=sys.stderr,
		)
		return [{"op": "create_issue", "title": title, "body": body, "labels": [], "wait_on": ctx["item"]}]
	triage = fixup_triage_route(ctx)
	if triage["reason"] != "not_triage_issue":
		# Stdout carries the ops JSON; the route line goes to the job log.
		print(
			f"UNBLOCK_FIXUP_ROUTE item={ctx['item']} pr={triage['owner_pr']} route={triage['route']} reason={triage['reason']}"
			+ (f" tracking={triage['tracking']}" if triage["tracking"] else ""),
			file=sys.stderr,
		)
	if triage["route"] == "project":
		# #10877: the fix-up belongs on the project branch the owning PR merged
		# into; the poller binds the request through `owner_pr` (never model text).
		request = "\n".join(
			[
				f"<!-- ai:unblock-fixup-request:v1 item={ctx['item']} id=unblock-{ctx['item']}-r{verdict['round']} owner_pr={triage['owner_pr']} -->",
				f"### {title}",
				"",
				body,
			]
		)
		return [{"op": "comment", "issue": triage["tracking"], "body": request}]
	if ctx["tracking"]:
		# A project's state is the poller's: it files the fix-up into the
		# current wave (adopt_unblock_fixup_requests) and posts the wait marker.
		request = "\n".join(
			[
				f"<!-- ai:unblock-fixup-request:v1 item={ctx['item']} id=unblock-{ctx['item']}-r{verdict['round']} -->",
				f"### {title}",
				"",
				body,
			]
		)
		return [{"op": "comment", "issue": ctx["tracking"], "body": request}]
	return [{"op": "create_issue", "title": title, "body": body, "labels": [], "wait_on": ctx["item"]}]


# How a fix-up wait can end (#8191); used in followup-handoff text.
FIXUP_DONE_TEXTS = ("merged", "closed as already implemented")


def _protected_handoff_ops(ctx: dict, verdict: dict, retryable: bool = False, fixup_done_text: str = "merged") -> list[dict]:
	"""Operator handoff for a protected-path rejection: no fix-up, the item stays blocked.

	`retryable` marks the WARNING op `handoff_retry: true` for a handoff the
	next judge run retries when a write fails (followup-handoff, #7287).
	"""
	item = ctx["item"]
	rejection = ctx["protected_rejection"]
	run = rejection["run"]
	paths = rejection["paths"]
	shown = ", ".join(f"`{path}`" for path in paths[:PROTECTED_HANDOFF_SHOWN_PATHS])
	more = len(paths) - PROTECTED_HANDOFF_SHOWN_PATHS
	paths_line = "Protected paths: " + shown + (f" and {more} more" if more > 0 else "")
	if rejection["truncated"]:
		paths_line += " (the rejection listed only the first 100 paths)"
	name = verdict["verdict"]
	# A retryable handoff follows a fix-up that already merged (#7287), so its
	# text must not claim no fix-up exists.
	lead = (
		f"The unblock judge's earlier `{name}` fix-up {fixup_done_text}, but implementation run {run} was rejected by the automation-path grant guard"
		" and that is still the newest guard result, so no resume command was posted. "
		if retryable else
		f"The unblock judge chose `{name}`, but implementation run {run} was rejected by the automation-path grant guard. "
		"A fix-up issue would hit the same guard, so none was created. "
	)
	body = "\n".join(
		[
			lead + "This issue stays blocked until a person grants or makes the change.",
			"",
			paths_line,
			"",
			f"Change: {verdict.get('instructions', '')}",
			"",
			f"Why: {verdict['reason']}",
			"",
			f"<!-- ai:unblock-wait:v1 item={item} reason=operator_handoff run={run} -->",
		]
	)
	# An `_ENABLED` operator_step may carry no operator_instructions; fall back to the change itself.
	operator_text = (verdict.get("operator_instructions") if name == "operator_step" else "") or verdict.get("instructions")
	step = {
		"title": f"Make the protected-path change for #{item}",
		"instructions": "\n".join(
			[
				_one_line(operator_text or ""),
				f"Rejected run: {run}",
				"Paths: " + ", ".join(paths[:PROTECTED_HANDOFF_SHOWN_PATHS]) + (f" and {more} more" if more > 0 else ""),
			]
		),
	}
	# Only a placeholder a person must set keeps code dormant; an `_ENABLED`
	# flag ships on (see _placeholder_needs_person).
	if name == "operator_step" and verdict.get("placeholder") and _placeholder_needs_person(verdict["placeholder"]):
		step["dormant_until"] = verdict["placeholder"]
	# The operator step goes first: unblock_run_ops skips later writes after a
	# failure, so the hold marker (which stops later judge runs) is posted only
	# once the operator step is recorded. For a verdict handoff the verdict is
	# already recorded, so a failed handoff is not retried; unblock_run_ops still
	# sends a WARNING. A `retryable` handoff (#7287) keeps its fix-up wait open,
	# so the next judge run retries it.
	warning = {
		"op": "telegram", "level": "WARNING",
		"text": f"Operator handoff for #{item}: automation-path guard rejected run {run}; no fix-up created, the item stays blocked",
	}
	if retryable:
		resumed_text = "merged fix-up not resumed" if fixup_done_text == "merged" else f"fix-up {fixup_done_text}, not resumed"
		warning["text"] = f"Operator handoff for #{item}: automation-path guard rejected run {run}; {resumed_text}, the item stays blocked"
		warning["handoff_retry"] = True
	return [
		{"op": "operator_step", "key": f"unblock-{item}", "source": f"Unblock judge, #{item}", "steps": [step]},
		{"op": "comment", "issue": item, "body": body},
		warning,
	]


def followup_handoff_ops(ctx: dict, fixup: int, verdict_name: str, fixup_done_text: str = "merged") -> list[dict]:
	"""The handoff for a merged fix-up whose item is still held by an automation-path rejection (#7287).

	The fix-up was filed for a `descope` / `operator_step` verdict recorded
	after the rejection; resuming the item would hit the same guard, so it is
	handed to an operator instead. The verdict text is fixed, never model text.
	"""
	if fixup < 1:
		raise UsageError("--fixup must be an issue number")
	if verdict_name not in PROTECTED_HANDOFF_VERDICTS:
		raise UsageError(f"--verdict must be one of {list(PROTECTED_HANDOFF_VERDICTS)}")
	if fixup_done_text not in FIXUP_DONE_TEXTS:
		raise UsageError(f"--done-text must be one of {list(FIXUP_DONE_TEXTS)}")
	rejection = ctx.get("protected_rejection")
	if not rejection:
		raise UsageError("followup-handoff needs a valid protected_rejection in the context")
	synthetic = {
		"verdict": verdict_name,
		"reason": (
			f"Fix-up #{fixup} {fixup_done_text}, but the newest guard result on this issue is still the automation-path grant guard's"
			f" rejection of run {rejection['run']}; resuming would hit the same guard."
		),
		"instructions": "Grant the listed paths in the issue's files_touched block or make the change by hand, then clear ai:scope-blocked.",
	}
	ops = _protected_handoff_ops(ctx, synthetic, retryable=True, fixup_done_text=fixup_done_text)
	# Its own key: the newest comment for a key supersedes earlier ones, so
	# reusing `unblock-<item>` would replace the original operator_step entry
	# (its instructions and dormant_until placeholder) with this generic one.
	ops[0]["key"] = f"unblock-handoff-{ctx['item']}"
	return ops


def hold_description(kind: str, ref: str) -> str:
	"""Plain words for a hold condition, for comments and resume notes."""
	if kind == "pr_on_branch":
		pr, _, branch = ref.partition("@")
		return f"pull request #{pr} merged and on `{branch}`"
	if kind == "item_closed":
		return f"#{ref} closed"
	if kind == "placeholder_retired":
		return f"operator step `{ref}` done"
	if kind == "pr_check_green":
		pr, _, check = ref.partition("@")
		check_name = unquote(check).replace("`", "'")
		return f"the `{check_name}` check passing on pull request #{pr}'s current head"
	if kind == "workflow_run":
		# Issue #11231: <file>@<branch>; the judge writes the marker itself.
		workflow, _, branch = ref.partition("@")
		return f"a run of workflow `{workflow}` on `{branch}` that started after the hold"
	if kind == "pr_mergeable":
		# Issue #11273: the integration PR merges without conflicts.
		return f"pull request #{ref} merging without conflicts"
	raise UsageError(f"unknown hold kind {kind!r}")


OWN_PR_HOLD_REF_RE = re.compile(r"^(?P<pr>[1-9][0-9]{0,9})@(?P<branch>.+)$")


def _own_pr_hold_handback_enabled(env: object = None) -> bool:
	"""UNBLOCK_OWN_PR_HOLD_HANDBACK_ENABLED (#11787): only `false` (any case) turns it off."""
	env = os.environ if env is None else env
	return str(env.get("UNBLOCK_OWN_PR_HOLD_HANDBACK_ENABLED", "") or "").strip().lower() != "false"


OWN_PR_HOLD_DEFAULT_HOLD_LABELS = "ai:needs-human,ai:security-pass-failed,ai:review-blocked,ai:scope-blocked"


def _own_pr_hold_labels(env: object) -> set[str]:
	"""MERGE_LEASE_HOLD_LABELS as scripts/pr_checks_lib.sh _merge_lease_hold_labels reads it
	(unset = its default list; empty, `none` or `off` = no hold label; the wait label never counts), lower-cased."""
	raw = env.get("MERGE_LEASE_HOLD_LABELS")
	raw = OWN_PR_HOLD_DEFAULT_HOLD_LABELS if raw is None else str(raw)
	if "".join(raw.split()).lower() in ("", "none", "off"):
		return set()
	wait = (str(env.get("MERGE_LEASE_WAIT_LABEL", "") or "") or "ai:merge-lease-wait").lower()
	return {e.strip().lower() for e in raw.split(",") if e.strip() and e.strip().lower() not in ("none", "off", wait)}


def own_pr_hold_handback(ctx: dict, kind: str, ref: str, pr_facts: object, env: object = None) -> dict:
	"""Issue #11787: hand an item whose `pr_on_branch` hold waits on its own
	approved, green implementation PR back to the merge path (see the
	`own-pr-hold-handback` usage). Pure; any malformed field keeps the hold."""

	def keep(reason: str, pr: int | None = None) -> dict:
		return {"decision": "keep", "reason": reason, "pr": pr, "ops": []}

	env = os.environ if env is None else env
	if not _own_pr_hold_handback_enabled(env):
		return keep("disabled")
	match = OWN_PR_HOLD_REF_RE.fullmatch(ref) if isinstance(ref, str) else None
	if kind != "pr_on_branch" or not isinstance(ctx, dict) or ctx.get("kind") != "issue" or match is None \
			or not _safe_branch_ref(match.group("branch")):
		return keep("not_pr_on_branch")
	pr = int(match.group("pr"))
	branch = match.group("branch")
	labels = ctx.get("labels") if isinstance(ctx.get("labels"), list) else []
	if ctx.get("stop") != "needs-human" or "ai:needs-human" not in labels:
		return keep("not_needs_human", pr)
	if "ai:done" not in labels:
		return keep("no_done_label", pr)
	own = ctx.get("own_prs")
	if not isinstance(own, dict) or own.get("status") != "ok" or not isinstance(own.get("prs"), list):
		return keep("own_prs_unavailable", pr)
	entry = next((row for row in own["prs"] if isinstance(row, dict) and row.get("number") == pr), None)
	if entry is None:
		return keep("not_own_pr", pr)
	if entry.get("head_gate") != "success" or entry.get("ci_final") != "success":
		return keep("not_green", pr)
	# `unknown`: an unreadable state, or GitHub still computing it; a later run retries.
	if entry.get("mergeable_state") in ("dirty", "draft", "unknown") or not isinstance(entry.get("mergeable_state"), str):
		return keep("not_mergeable", pr)
	if not isinstance(pr_facts, dict) or pr_facts.get("state") != "open" or pr_facts.get("merged") is True \
			or not isinstance(pr_facts.get("base_ref"), str) or not pr_facts.get("base_ref"):
		return keep("facts_unavailable", pr)
	if pr_facts["base_ref"] != branch:
		return keep("base_mismatch", pr)
	# The green statuses come from the earlier own_prs read: they count only
	# for the head this later PR read still shows.
	facts_head = pr_facts.get("head_sha")
	if not isinstance(facts_head, str) or not CI_OWNER_SHA_RE.fullmatch(facts_head):
		return keep("facts_unavailable", pr)
	if facts_head != entry.get("head_sha"):
		return keep("head_moved", pr)
	# An owner hold on the PR itself (as _merge_lease_pr_eligible reads it):
	# the merge path would refuse the PR, so the item stays with a human.
	title, pr_labels = pr_facts.get("title"), pr_facts.get("labels")
	if not isinstance(title, str) or not isinstance(pr_labels, list):
		return keep("facts_unavailable", pr)
	hold_labels = _own_pr_hold_labels(env)
	if "[skip ai]" in title.lower() or any(isinstance(name, str) and name.lower() in hold_labels for name in pr_labels):
		return keep("pr_owner_hold", pr)
	# MERGE_LEASE_HOLD_LABELS absent from this environment (.github/workflows/unblock_judge.yml
	# forwards it since #11861, so this is a direct run): a repository's own hold label cannot be
	# told apart from the default list, so any label outside the pipeline's `ai:` namespace
	# keeps the hold (fail closed) rather than handing back a PR the merge lease refuses.
	if env.get("MERGE_LEASE_HOLD_LABELS") is None \
			and any(not isinstance(name, str) or not name.strip().lower().startswith("ai:") for name in pr_labels):
		return keep("hold_labels_unknown", pr)
	return {"decision": "handback", "reason": "own_pr_green", "pr": pr,
		"ops": [{"op": "remove_label", "issue": ctx["item"], "label": "ai:needs-human"}]}


def integration_cap_park_marker(item: int) -> str:
	"""Last line of an integration-cap park comment (#11273); scripts/unblock_judge.sh matches it verbatim."""
	return f"<!-- ai:unblock-wait:v1 item={item} reason=integration_cap_parked -->"


def followup_marker(item: int) -> str:
	"""Line 3 of an accept_with_followup follow-up body (#11990); scripts/unblock_judge.sh matches it verbatim."""
	return f"<!-- ai:unblock-followup:v1 item={item} -->"


# Issue #11273 (re-issue of #11203): the integration lifetime-cap route.
INTEGRATION_CAP_ERROR_RE = re.compile(r"^lifetime dispatch cap \([0-9]{1,6}\) reached$")
INTEGRATION_CAP_BRANCH_RE = re.compile(r"^orchestrator/project-[1-9][0-9]*$")
INTEGRATION_CAP_PATH_RE = re.compile(r"^[A-Za-z0-9._@+-][A-Za-z0-9._/@+-]{0,199}$")
INTEGRATION_CAP_MAX_FILES = 20
INTEGRATION_CAP_TEXT_MAX = 1200
INTEGRATION_CAP_STOP = "project-failed"


def _integration_cap_pr_number(value: object) -> int | None:
	if isinstance(value, bool):
		return None
	if isinstance(value, int):
		return value if value > 0 else None
	if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,8}", value):
		return int(value)
	return None


def _integration_cap_files(value: object) -> list[str]:
	"""The recorded conflicting files, re-validated: plain paths only, at most 20."""
	if not isinstance(value, list):
		return []
	files: list[str] = []
	for path in value:
		if (
			isinstance(path, str) and INTEGRATION_CAP_PATH_RE.fullmatch(path) and ".." not in path.split("/")
			and path not in files
		):
			files.append(path)
		if len(files) >= INTEGRATION_CAP_MAX_FILES:
			break
	return files


def integration_cap_merge_text(state: dict, pr_facts: dict, max_len: int = INTEGRATION_CAP_TEXT_MAX) -> str:
	"""One line naming the conflicting files and the exact merge; never starts with `/`.

	`max_len` is the length budget: file names are dropped before the merge
	command is cut, so a caller that prefixes a sentence passes what is left.
	"""
	branch = state.get("integration_branch")
	branch = branch if isinstance(branch, str) and INTEGRATION_CAP_BRANCH_RE.fullmatch(branch) else ""
	base = pr_facts.get("base_ref") if isinstance(pr_facts, dict) else None
	# An unread PR leaves the base unknown: never assume `main` (a consumer's
	# default branch may differ). `origin/HEAD`, set from the remote by
	# `git remote set-head origin --auto`, is the remote's default branch, so
	# the command stays runnable as written.
	set_head = ""
	if isinstance(base, str) and _safe_branch_ref(base):
		base = f"origin/{base}"
	else:
		base = "origin/HEAD"
		set_head = "git remote set-head origin --auto && "
	files = _integration_cap_files(state.get("integration_sync_conflict_files"))
	head = f"Conflicting files: {', '.join(files)}." if files else (
		"Conflicting files: not recorded; run the merge below to see the conflicts."
	)
	if branch:
		merge = (
			f" Merge: `git fetch origin && {set_head}git checkout {branch} && git merge {base}`,"
			f" resolve the conflicts, then push `{branch}`."
		)
	else:
		merge = (
			f" Merge: fetch origin, check out the project's integration branch, run `{set_head}git merge {base}`,"
			" resolve the conflicts, then push the integration branch."
		)
	text = head + merge
	if len(text) > max_len:
		# Drop file names from the end until the merge command fits.
		while files and len(text) > max_len:
			files = files[:-1]
			head = f"Conflicting files: {', '.join(files)}, and more." if files else "Conflicting files: too many to list."
			text = head + merge
	return text[:max_len]


# Issue #11513: re-arm the integration conflict resolver while a lifetime-cap
# `pr_mergeable` hold is open. The per-head budget lives in one marker line
# inside the trusted hold comment, above the hold marker (which stays last).
INTEGRATION_REARM_MARKER_RE = re.compile(r"^<!-- ai:integration-rearm:v1 main_sha=([0-9a-f]{40}) attempts=([0-9]{1,2}) -->$")
INTEGRATION_REARM_PER_HEAD_DEFAULT = 2
INTEGRATION_REARM_PER_HEAD_MAX = 5
# `attempts=99` marks the head the resolver already failed on as spent without
# a re-arm dispatch: above any per-head budget (so raising the budget never
# reopens it), and the judge's met branch does not log it as a re-arm resolve.
INTEGRATION_REARM_SPENT = 99
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def integration_rearm_marker(main_sha: str, attempts: int) -> str:
	return f"<!-- ai:integration-rearm:v1 main_sha={main_sha} attempts={attempts} -->"


def integration_rearm_parse_marker(body: object) -> tuple[str, int] | None:
	"""The last well-formed re-arm marker line in a hold body; a malformed one counts as absent."""
	if not isinstance(body, str):
		return None
	found = None
	for line in body.splitlines():
		match = INTEGRATION_REARM_MARKER_RE.fullmatch(line.strip())
		if match:
			found = (match.group(1), int(match.group(2)))
	return found


def _integration_rearm_per_head(raw: object) -> int:
	try:
		value = int(str(raw).strip())
	except (TypeError, ValueError):
		return INTEGRATION_REARM_PER_HEAD_DEFAULT
	return max(1, min(INTEGRATION_REARM_PER_HEAD_MAX, value))


def integration_rearm_decide(state: object, pr_facts: object, hold_body: object, per_head: object) -> dict:
	"""Whether to dispatch one more resolver run for the current default-branch head.

	Pure (no API call). The head is the integration PR's `base_sha`. The head
	the resolver already failed on (`integration_conflict_episode_base_sha`)
	gets no attempt; every other head gets at most `per_head` (clamped 1..5).
	`marker` is the line the caller writes into the hold before it dispatches.
	"""
	budget = _integration_rearm_per_head(per_head)
	facts = pr_facts if isinstance(pr_facts, dict) else {}
	state_obj = state if isinstance(state, dict) else {}
	main_sha = str(facts.get("base_sha") or "").strip().lower()
	previous = integration_rearm_parse_marker(hold_body)
	# A skip that does not consume the head keeps the previous marker as it was.
	kept = integration_rearm_marker(previous[0], previous[1]) if previous else ""
	if not _SHA40_RE.fullmatch(main_sha):
		return {"decision": "skip", "reason": "base_unknown", "main_sha": "", "attempts": 0, "marker": kept}
	attempts = previous[1] if previous and previous[0] == main_sha else 0
	if facts.get("state") != "open" or facts.get("merged") is True or facts.get("mergeable") is not False:
		return {"decision": "skip", "reason": "not_conflicting", "main_sha": main_sha, "attempts": attempts, "marker": kept}
	episode_base = str(state_obj.get("integration_conflict_episode_base_sha") or "").strip().lower()
	if previous is None and episode_base == main_sha:
		# The resolver already spent its budget on this head: mark it spent
		# (no dispatch made, so not a count of re-arm attempts).
		return {"decision": "skip", "reason": "same_head", "main_sha": main_sha, "attempts": INTEGRATION_REARM_SPENT,
			"marker": integration_rearm_marker(main_sha, INTEGRATION_REARM_SPENT)}
	if attempts >= budget:
		return {"decision": "skip", "reason": "budget_spent", "main_sha": main_sha, "attempts": attempts,
			"marker": integration_rearm_marker(main_sha, min(attempts, 99))}
	attempts += 1
	return {"decision": "dispatch", "reason": "new_head" if attempts == 1 else "retry_head", "main_sha": main_sha,
		"attempts": attempts, "marker": integration_rearm_marker(main_sha, attempts)}


def integration_cap_route(ctx: dict, state: object, pr_facts: object, decision: object) -> dict:
	"""Resume, hold or park a project failed by the integration lifetime cap; never an operator_step.

	Pure: reads only the trusted state, the integration PR facts and the ledger
	decision the judge already holds (no API call).
	"""
	def result(route: str, reason: str, pr: int | None = None, verdict: dict | None = None,
		ops: list[dict] | None = None, merge_text: str = "") -> dict:
		return {"route": route, "reason": reason, "pr": pr, "verdict": verdict, "ops": ops or [], "merge_text": merge_text}

	if ctx["kind"] != "project" or ctx["stop"] != INTEGRATION_CAP_STOP:
		return result("none", "not_project_failed")
	if not isinstance(state, dict) or state.get("status") != "failed" or state.get("integration_sync_status") != "failed":
		return result("none", "not_integration_failed")
	error = state.get("integration_sync_last_error")
	if not isinstance(error, str) or not INTEGRATION_CAP_ERROR_RE.fullmatch(error):
		return result("none", "not_lifetime_cap")
	facts = pr_facts if isinstance(pr_facts, dict) else {}
	allowed = decision.get("allowed") if isinstance(decision, dict) else None
	allowed = [name for name in allowed if isinstance(name, str)] if isinstance(allowed, list) else []
	item = ctx["item"]
	pr = _integration_cap_pr_number(state.get("final_merge_pr"))
	merge_text = integration_cap_merge_text(state, facts)

	def park(reason: str) -> dict:
		body = "\n".join([
			"## Unblock judge: integration cap",
			"",
			"Integration self-healing hit its lifetime dispatch cap and the unblock judge has no automated route left"
			f" ({reason}). A person must merge the default branch into the integration branch by hand.",
			"",
			merge_text,
			"",
			# A scan-throttle marker (`reason=`, no `hold=`, so no hold parser
			# reads it): scripts/unblock_scan.py's recent_verdict skip then
			# re-dispatches a parked project once per --marker-hours, not on
			# every tick; the judge refreshes it on each parked run.
			integration_cap_park_marker(item),
		])
		# The park (or page) op runs before the comment: the judge treats the
		# park comment as proof the item is parked, so a failed park op must
		# leave no comment behind and the next run retries it.
		ops: list[dict] = []
		if ctx["needs_human_digest"]:
			ops.append({"op": "needs_human", "issue": item, "kind": "project", "stop": INTEGRATION_CAP_STOP, "reason": reason})
		else:
			# The digest is off (NEEDS_HUMAN_DIGEST_ENABLED=false): page instead.
			ops.append({
				"op": "telegram", "level": "WARNING",
				"text": f"Unblock judge: project #{item} hit the integration lifetime cap and needs a manual merge ({reason}).",
			})
		ops.append({"op": "comment", "issue": item, "body": body})
		return result("park", reason, pr, None, ops, merge_text)

	def wait_verdict(reason_text: str) -> dict:
		return {"verdict": "wait", "wait_for": {"kind": "pr_mergeable", "pr": pr}, "reason": reason_text}

	if pr is None:
		return park("integration_cap_no_open_pr")
	merged = facts.get("merged") is True
	pr_state = facts.get("state")
	if not merged and pr_state == "closed":
		return park("integration_cap_no_open_pr")
	clean = merged or (
		pr_state == "open" and facts.get("mergeable") is True and facts.get("mergeable_state") != "dirty"
	)
	if clean:
		if "retry_budget" in allowed:
			verdict = {
				"verdict": "retry_budget",
				"reason": f"Integration PR #{pr} now merges without conflicts, so the integration lifetime cap no longer applies.",
				# No paths and no git commands: these instructions pass the sandbox check.
				"instructions": (
					f"Integration PR #{pr} now merges without conflicts; resume the project with a fresh"
					" integration conflict budget."
				),
				"target_repo": "consumer",
			}
			return result("resume", "pr_mergeable", pr, verdict, None, merge_text)
		# Without a retry_budget round the resume would carry no new round
		# marker, so the poller's once-per-round guard (#11212) would keep the
		# lifetime counter at the cap: a person decides instead.
		return park("integration_cap_no_verdict")
	if "wait" in allowed:
		reason = "pr_conflicting" if pr_state == "open" and facts.get("mergeable") is False else "pr_state_unknown"
		lead = (
			f"Integration PR #{pr} still conflicts with the default branch."
			if reason == "pr_conflicting"
			else f"Integration PR #{pr}'s merge state is not known yet (GitHub may still be computing it)."
		)
		# The ledger cuts a reason at INTEGRATION_CAP_TEXT_MAX: budget the merge
		# text after the lead so the merge command is never the part cut off.
		hold_text = integration_cap_merge_text(state, facts, INTEGRATION_CAP_TEXT_MAX - len(lead) - 1)
		return result("hold", reason, pr, wait_verdict(f"{lead} {hold_text}"), None, merge_text)
	return park("integration_cap_no_verdict")


def plan(verdict: dict, ctx: dict) -> list[dict]:
	name = verdict.get("verdict")
	item = ctx["item"]
	ops: list[dict] = []
	# #10772: a descope's follow-up goes last, after any mixed heal ops, so a
	# failed best-effort create can never skip the heal report (the executor
	# skips later ops once one fails).
	descope_followup: list[dict] = []
	# Issue #11958: a re-issued or closed PR's own issue is commented on and
	# closed last, so a failed write never skips a heal report or follow-up.
	source_issue_followup: list[dict] = []
	if name == "wait":
		# A hold acts later, when its condition is met (hold-followup); the
		# judge posts the hold itself and never asks for operations here.
		return []
	if ctx["kind"] == "pr" and not ctx["pr_trusted"] and name in ("reissue", "descope", "operator_step", "accept_with_followup"):
		return _untrusted_pr_ops(ctx, name)
	route = _harness_route(verdict, ctx)
	# Harness-owned work goes to a heal report before the protected-path
	# operator handoff, which would ask for the change in this repository.
	if route["mode"] == "harness":
		return _harness_ops(ctx, verdict, route)
	if name in PROTECTED_HANDOFF_VERDICTS and ctx.get("protected_rejection"):
		handoff = _protected_handoff_ops(ctx, verdict)
		if route["mode"] == "mixed":
			handoff += _mixed_heal_ops(ctx, verdict, route)
		return handoff
	# #10383: a fix-up for a head it cannot be routed to could never be
	# planned, so the PR is parked instead (the judge normally rewrites the
	# verdict to a close first, see fixup-route). With the digest off the
	# fix-up is filed without the line, as before.
	# #10973: a self-hosted runtime fix-up for the final PR is filed on the
	# default branch instead of being parked.
	if (
		name in PROTECTED_HANDOFF_VERDICTS and ctx["needs_human_digest"] and fixup_head_route(ctx)["route"] == "refuse"
		and not _self_hosted_runtime_fixup(verdict, ctx)
	):
		parked = [{"op": "needs_human", "issue": item, "kind": ctx["kind"], "stop": ctx["stop"], "reason": FIXUP_HEAD_UNROUTABLE_REASON}]
		return parked + (_mixed_heal_ops(ctx, verdict, route) if route["mode"] == "mixed" else [])
	# #10383: the parking close fixup-route wrote for a refused mixed remedy
	# still files the heal report for its harness-owned half. Only fixup-route
	# writes this terminal reason (validate never accepts it from the model).
	if (
		name == "close" and verdict.get("terminal_reason") == FIXUP_HEAD_UNROUTABLE_REASON and ctx["needs_human_digest"]
		and verdict.get("parked_verdict") in PROTECTED_HANDOFF_VERDICTS and fixup_head_route(ctx)["route"] == "refuse"
	):
		parked_original = {**verdict, "verdict": verdict["parked_verdict"]}
		parked_route = _harness_route(parked_original, ctx)
		parked = [{"op": "needs_human", "issue": item, "kind": ctx["kind"], "stop": ctx["stop"], "reason": FIXUP_HEAD_UNROUTABLE_REASON}]
		return parked + (_mixed_heal_ops(ctx, parked_original, parked_route) if parked_route["mode"] == "mixed" else [])
	if name == "retry_budget":
		ops += [{"op": "comment", "issue": item, "body": f"Next attempt, per the unblock judge: {verdict['instructions']}"}]
		ops += reset_ops(ctx, verdict["instructions"])
	elif name == "auto_answer":
		if "ai:clarification" not in ctx["labels"] and "ai:planning" not in ctx["labels"]:
			ops.append({"op": "add_labels", "issue": item, "labels": ["ai:clarification"]})
		ops.append(
			{
				"op": "auto_decision",
				"issue": item,
				"decision": {
					"qid": f"U{verdict['round']}",
					"question": f"Unblock #{item} (stop {ctx['stop']})",
					"pick": _one_line(verdict["answer"]),
					"why": _one_line(verdict["reason"]),
				},
			}
		)
		ops.append({"op": "comment", "issue": item, "body": f"/answer {verdict['answer']}"})
		if "ai:clarification" not in ctx["labels"] and "ai:planning" not in ctx["labels"] and _stop_label(ctx["stop"]) in ctx["labels"]:
			ops.append({"op": "remove_label", "issue": item, "label": _stop_label(ctx["stop"])})
	elif name == "descope":
		ops += _fixup_ops(ctx, verdict, "descope")
		# #10772: a project descope files a follow-up for the scope it drops
		# (fail open when `dropped_scope` is missing); appended at the end.
		descope_followup = _descope_followup_ops(ctx, verdict)
	elif name == "operator_step" and verdict.get("no_code_change") is True and not verdict.get("placeholder"):
		# Issue #11213 (AUD-005, #11119): the operator step needs no repository
		# file change, so only the operator handoff is recorded; no fix-up issue
		# or request comment is filed, and the item stays blocked.
		print(f"UNBLOCK_OPERATOR_HANDOFF item={item} reason=no_code_change", file=sys.stderr)
		# The operator steps are the whole handoff here (no fix-up issue carries
		# them), so they keep the ledger's 1200-character cap (MAX_TEXT in
		# scripts/unblock_ledger.py, which also strips comment delimiters)
		# instead of the 300-character MAX_COMMAND_TEXT cut of _one_line.
		handoff_steps_text = " ".join(str(verdict.get("operator_instructions") or "").split())[
			:DESCOPE_FOLLOWUP_TEXT_MAX
		] or _one_line(verdict.get("instructions") or "")
		ops.append(
			{
				"op": "operator_step",
				"key": f"unblock-{item}",
				"source": f"Unblock judge, #{item}",
				"steps": [
					{
						"title": f"Clear the block on #{item}",
						"instructions": handoff_steps_text,
					}
				],
			}
		)
		# The hold reuses the #9484 operator-step escalation marker: the judge
		# skips the item (reason=operator_escalated) until a trusted slash
		# command follows it, so a later round cannot restart the no-op
		# pipeline. It goes after the operator step, so it is posted only once
		# the step is recorded (unblock_run_ops skips later writes on failure).
		ops.append(
			{
				"op": "comment",
				"issue": item,
				"body": "\n".join(
					[
						"The unblock judge chose `operator_step` with no code change, so no fix-up was filed."
						" This item stays blocked until a person does the step.",
						"",
						"The recorded operator step:",
						"",
						f"> {handoff_steps_text}",
						"",
						f"Why: {_one_line(verdict.get('reason') or '')}",
						"",
						"Do the step, then post this item's resume command.",
						"",
						f"<!-- ai:unblock-wait:v1 item={item} escalated=operator_step ref=NO_CODE_CHANGE -->",
					]
				),
			}
		)
		# Same op shape and text prefix as _protected_handoff_ops, so a failed
		# write still pages through unblock_run_ops' operator-handoff WARNING.
		ops.append(
			{
				"op": "telegram",
				"level": "WARNING",
				"text": f"Operator handoff for #{item}: no code change; no fix-up created, the item stays blocked",
			}
		)
	elif name == "operator_step":
		ops += _fixup_ops(ctx, verdict, "operator step")
		if _placeholder_needs_person(verdict["placeholder"]):
			ops.append(
				{
					"op": "operator_step",
					"key": f"unblock-{item}",
					"source": f"Unblock judge, #{item}",
					"steps": [
						{
							"title": f"Clear the block on #{item}",
							"instructions": verdict["operator_instructions"],
							"dormant_until": verdict["placeholder"],
						}
					],
				}
			)
			ops.append({"op": "telegram", "level": "WARNING", "text": f"Operator step needed for #{item}: {verdict['placeholder']}"})
	elif name == "override_guard":
		if ctx["stop"] == "scope-blocked":
			ops.append({"op": "edit_files_touched", "issue": item, "paths": verdict["paths"]})
		# Issue #9534: resume through reset_ops, the one source of the guard-stop
		# rule (an older plan is approved, except on a routed planning scope block,
		# ai:blocked beside ai:scope-blocked, which re-plans with /reclarify and
		# drops both labels). The ledger offers override_guard only on an issue's
		# GUARD_STOPS; anything else keeps the old approve path.
		if ctx["kind"] == "issue" and ctx["stop"] in GUARD_STOPS:
			ops += reset_ops(ctx, verdict.get("reason", ""))
		else:
			ops += _approve(item, ctx["labels"], _stop_label(ctx["stop"]) if _stop_label(ctx["stop"]) in ctx["labels"] else "")
	elif name == "reissue":
		title = f"Re-issue of #{item}: {_lineage_title(ctx)}"[:240]
		body = "\n".join([f"Re-issued by the unblock judge from #{item}.", "", f"Specification: {verdict['instructions']}", "", f"Why: {verdict['reason']}"])
		security_issue = _is_security_issue(ctx)
		# A tracked security finding is split through the poller's fix-up
		# request; it carries the finding marker, from which the poller labels
		# the successor `ai:security` (#6541). Without a valid marker the
		# successor cannot be bound to the finding, standalone or tracked, so
		# nothing is split and the original keeps its block.
		if security_issue and (ctx.get("security_metadata_unsafe") or not ctx.get("security_finding_id")):
			return [
				{"op": "comment", "issue": item, "body": "This security finding stays open: its finding marker, dependency or target-branch metadata could not be carried to a replacement safely, so no re-issue was created."},
				{"op": "telegram", "level": "WARNING", "text": f"Unblock judge could not safely re-issue security finding #{item}; its metadata needs correction."},
			]
		# #10241 (G2): the issue's own green or lease-waiting PR is the work, and
		# an unknown read could duplicate it. Before the CI-owner superseded
		# close, which would close the issue and drop that PR from the lease.
		own_refusal = own_pr_guard(ctx)
		if own_refusal is not None:
			return [{"op": "comment", "issue": item, "body": own_refusal["body"]}]
		if security_issue and ctx.get("security_finding_id"):
			body = f"{SECURITY_FINDING_MARKER_PREFIX}{ctx['security_finding_id']} -->\n{body}"
		if security_issue and not ctx["tracking"]:
			if ctx.get("security_target_branch"):
				body += f"\n\n- Integration branch: `{ctx['security_target_branch']}`"
			if ctx.get("security_depends_on") is not None:
				body += f"\n- Depends on: #{ctx['security_depends_on']}"
		labels = [SECURITY_LABEL] if security_issue else []
		owner = ctx.get("ci_owner") if ctx["kind"] == "issue" and not ctx["tracking"] and not security_issue else None
		if owner and owner["state"] == "superseded":
			# #7032: the PR that owned this CI failure already merged green, so a
			# replacement issue would redo finished work.
			return [
				{
					"op": "comment",
					"issue": item,
					"body": f"Superseded: owning PR #{owner['number']} merged with its required checks passing at head `{owner['head_sha']}`. No re-issue was created.",
				},
				{"op": "close", "issue": item, "reason": "not_planned", "pr": False},
			]
		if owner and owner["state"] in ("open", "verified"):
			body = f"<!-- check-failure-triage:pr={owner['number']} -->\n{body}"
			if owner["state"] == "open":
				# Only the verified, open, same-repository PR head ref; never model text.
				body += f"\n\n- Integration branch: `{owner['head_ref']}`"
		if ctx["kind"] == "pr":
			# PR body lineage is author-controlled; never route its reissue
			# into an unverified project or reapprove an issue the close event closes.
			pr_labels: list[str] = []
			pr_target_branch = None
			if ctx.get("pr_source_present"):
				if ctx.get("pr_source_metadata_unsafe"):
					unsafe = [
						{"op": "comment", "issue": item, "body": "This pull request stays open: its linked issue's security finding marker, dependency or target-branch metadata could not be carried to a replacement safely, so no re-issue was created."},
						{"op": "telegram", "level": "WARNING", "text": f"Could not safely re-issue PR #{item}; its linked issue's metadata needs correction."},
					]
					# The harness part of a mixed verdict is still reported.
					return unsafe + (_mixed_heal_ops(ctx, verdict, route) if route["mode"] == "mixed" else [])
				if ctx.get("pr_source_finding_id"):
					body = f"{SECURITY_FINDING_MARKER_PREFIX}{ctx['pr_source_finding_id']} -->\n{body}"
					pr_labels = [SECURITY_LABEL]
				pr_target_branch = ctx.get("pr_source_target_branch")
			# #11436: a host-only conflict re-issue carries the source issue,
			# its approved plan, the source branch and the quoted spec, before
			# the Integration branch / Depends on lines and the provenance line.
			if ctx["stop"] == HOST_ONLY_REISSUE_STOP and ctx["pr_trusted"] and ctx.get("pr_source_metadata_unsafe") is not True:
				body += "\n\n" + _host_only_reissue_source_section(ctx, len(body))
			pr_target_branch = pr_target_branch or ctx.get("pr_base_branch")
			if pr_target_branch:
				body += f"\n\n- Integration branch: `{pr_target_branch}`"
			if ctx.get("pr_source_present") and ctx.get("pr_source_depends_on") is not None:
				body += f"\n- Depends on: #{ctx['pr_source_depends_on']}"
			ops.append({"op": "create_issue", "title": title, "body": body + "\n\n" + _provenance_line(ctx), "labels": pr_labels, "wait_on": None})
			ops.append({"op": "close", "issue": item, "reason": "not_planned", "pr": True})
			source_issue_followup = _source_issue_ops(ctx, "reissue")
		elif ctx["tracking"]:
			ops.append(
				{
					"op": "comment",
					"issue": ctx["tracking"],
					"body": "\n".join(
						[
							f"<!-- ai:unblock-fixup-request:v1 item={item} id=unblock-{item}-r{verdict['round']} -->",
							f"### {title}",
							"",
							body,
						]
					),
				}
			)
			if not security_issue:
				ops.append({"op": "close", "issue": item, "reason": "not_planned", "pr": False})
		else:
			ops.append({"op": "create_issue", "title": title, "body": body, "labels": labels, "wait_on": None})
			if not security_issue or ctx.get("security_finding_id"):
				ops.append({"op": "close", "issue": item, "reason": "not_planned", "pr": False})
				# #10241 (G3): retire the issue's other own open PRs.
				ops += _own_pr_retire_ops(ctx, owner)
		if security_issue and (ctx["tracking"] or not ctx.get("security_finding_id")):
			location = f"the re-issue request recorded on tracking issue #{ctx['tracking']}" if ctx["tracking"] else "the newest issue that links this one"
			ops.append({"op": "comment", "issue": item, "body": f"This security finding stays open; it is tracked here until a linked fix is merged. Re-issue: see {location}."})
	elif name == "accept_with_followup":
		if _is_security_issue(ctx):
			# A security finding is never waived with an unbound follow-up; the
			# block label stays so the scan keeps seeing it (#6541).
			return [
				{
					"op": "comment",
					"issue": item,
					"body": "This security finding stays open and blocked: the unblock judge cannot accept it with a follow-up. "
					"A split must be a security-labelled re-issue bound to this finding; it stays tracked here until a linked fix is merged."
					"\n\nWhy: " + _one_line(verdict["reason"]),
				},
				{"op": "telegram", "level": "WARNING", "text": f"Unblock judge refused accept_with_followup for security finding #{item} ({ctx['stop']}); the block is kept."},
			]
		# Issue #11990: the marker on line 3 binds the follow-up to the item so
		# the executor can reuse an open one; the first line is unchanged (§10:
		# files_touched_scope_guard.py and orphan_fixup_close.py match it).
		followup_body = "\n".join(
			[
				f"Accepted with this follow-up by the unblock judge (#{item}).",
				"",
				followup_marker(item),
				"",
				f"Follow-up: {verdict['instructions']}",
			]
		)
		# Issue #11795: a project item's follow-up is planned on the project's
		# integration branch, where the item's code lives.
		followup_branch, followup_branch_reason = _followup_integration_branch(ctx)
		if ctx["tracking"]:
			_followup_branch_log(ctx, "routed" if followup_branch else "omitted", followup_branch_reason)
		if followup_branch:
			followup_body += f"\n\n- Integration branch: `{followup_branch}`"
		if ctx["kind"] == "pr":
			followup_body += "\n\n" + _provenance_line(ctx)
		ops.append(
			{
				"op": "create_issue",
				"title": f"Follow-up to #{item}: {_lineage_title(ctx)}"[:240],
				"body": followup_body,
				"labels": [],
				"wait_on": None,
				"followup_item": item,
			}
		)
		ops += reset_ops(ctx, f"accepted with a follow-up issue: {verdict['reason']}")
	elif name == "cancelled":
		# Issue #11082: only a verdict whose evidence the judge re-checked itself.
		evidence = verdict.get("cancel_evidence")
		if not isinstance(evidence, dict) or evidence.get("status") != "verified" or evidence.get("kind") not in ("plan", "comment"):
			raise UsageError("cancelled needs verified cancel_evidence")
		if ctx["kind"] != "issue" or _is_security_issue(ctx):
			raise UsageError("cancelled applies only to an issue that is not a security finding")
		evidence_text = _cancel_evidence_text(evidence)
		# The fix-ups go first: a failed op skips every later one, and the item
		# stays open (and `cancelled` stays on the menu) only while it is not
		# closed, so a failure must never leave a closed item with open fix-ups.
		for fixup in ctx["cancel_fixups"]:
			ops.append({
				"op": "comment",
				"issue": fixup,
				"body": "\n".join([
					f"Closed as not planned: #{item} was cancelled by its owner, so this unblock fix-up for it has nothing left to do.",
					"",
					f"Evidence: {evidence_text}",
					"",
					f"<!-- ai:unblock-cancelled:v1 item={item} fixup={fixup} -->",
				]),
			})
			ops.append({"op": "close", "issue": fixup, "reason": "not_planned", "pr": False})
		ops.append({"op": "close", "issue": item, "reason": "not_planned", "pr": False})
		ops.append({"op": "add_labels", "issue": item, "labels": [CLOSED_LABEL]})
		ops.append({
			"op": "telegram",
			"level": "DEBUG",
			"text": f"Unblock judge closed #{item} as not planned: cancelled by its owner ({evidence['kind']} evidence); {len(ctx['cancel_fixups'])} fix-up(s) closed.",
		})
	elif name == "base_delivered":
		# Issue #11754: the base branch already delivers the open PR's goal. The
		# item is held for a person: never a close, a new issue, a resume or a
		# dispatch (docs/plans/issue-pr-audit-act-and-operator-steps-plan.md
		# rules out closing obsolete items automatically). The comparison is in
		# the judge's one verdict comment.
		if ctx["kind"] != "issue":
			raise UsageError("base_delivered applies only to an issue")
		delivered_by = verdict.get("delivered_by")
		merged_pr = delivered_by.get("pr") if isinstance(delivered_by, dict) else None
		if type(merged_pr) is not int or merged_pr < 1:
			raise UsageError("base_delivered needs delivered_by.pr")
		alert = {
			"op": "telegram",
			"level": "WARNING",
			"text": f"Unblock judge found #{item} already delivered on the base branch by PR #{merged_pr}; held for a person to close it or its PR ({ctx['stop']}).",
		}
		if ctx["needs_human_digest"]:
			ops.append({"op": "needs_human", "issue": item, "kind": ctx["kind"], "stop": ctx["stop"], "reason": "base_delivered"})
		else:
			ops.append({"op": "add_labels", "issue": item, "labels": ["ai:needs-human"]})
		ops.append(alert)
		return ops
	elif name == "close":
		terminal_reason = verdict.get("terminal_reason")
		if isinstance(terminal_reason, str) and terminal_reason and ctx["needs_human_digest"]:
			# Plan item 4a (D6): an exhausted budget parks the item; it is never closed.
			return [{"op": "needs_human", "issue": item, "kind": ctx["kind"], "stop": ctx["stop"],
				"reason": re.sub(r"[^a-z0-9_]", "", terminal_reason)[:40] or "exhausted"}]
		if _is_security_issue(ctx):
			ops.append({"op": "add_labels", "issue": item, "labels": [CLOSED_LABEL]})
			ops.append({"op": "comment", "issue": item, "body": "The unblock judge has no verdicts left for this security finding. It stays open until a linked fix is merged.\n\nWhy: " + _one_line(verdict["reason"])})
			ops.append({"op": "telegram", "level": "CRITICAL", "text": f"Unblock judge kept security finding #{item} open ({ctx['stop']}): {_one_line(verdict['reason'])}; a person must fix or triage it"})
			return ops
		if ctx["kind"] != "project":
			# A project's tracking issue is closed by the poller, which also
			# sets its state to abandoned (the close goes through the API, §19).
			ops.append({"op": "close", "issue": item, "reason": "not_planned", "pr": ctx["kind"] == "pr"})
		ops.append({"op": "add_labels", "issue": item, "labels": [CLOSED_LABEL]})
		ops.append({"op": "telegram", "level": "CRITICAL", "text": f"Unblock judge closed #{item} ({ctx['stop']}): {_one_line(verdict['reason'])}"})
		if ctx["kind"] == "pr":
			source_issue_followup = _source_issue_ops(ctx, "close")
	else:
		raise UsageError(f"unknown verdict {name!r}")
	if route["mode"] == "mixed":
		# The verdict's own fix-up stays; the harness part goes to a heal report.
		ops += _mixed_heal_ops(ctx, verdict, route)
	ops += descope_followup
	ops += source_issue_followup
	return ops


def regrant_ops(ctx: dict, run_id: str, paths: list[str]) -> list[dict]:
	"""Clear an automation-path latch the current guard no longer sets (Q54).

	The marker comment goes first: it is the once-per-rejection-run record, so
	a resume that fails afterwards is never retried for the same run.
	"""
	if ctx["kind"] != "issue" or ctx["stop"] != "scope-blocked":
		raise UsageError("regrant applies only to a scope-blocked issue")
	if not re.fullmatch(r"[0-9]+", str(run_id)) or not paths or not all(isinstance(path, str) for path in paths):
		raise UsageError("regrant needs the rejection run and its paths")
	item = ctx["item"]
	listing = "\n".join(f"- `{path}`" for path in paths)
	body = "\n".join([
		f"The automation-path grant guard rejected run {run_id}. The current guard grants every path it rejected,"
		" so the unblock judge cleared the latch without a verdict and resumed this issue. The implementation run"
		" checks the grant again before it commits.",
		"",
		listing,
		"",
		f"<!-- ai:unblock-regrant:v1 item={item} run={run_id} -->",
	])
	return [{"op": "comment", "issue": item, "body": body}] + reset_ops(ctx, f"current guard grants rejection run {run_id}")


def fixup_escalate_ops(ctx: dict, origin: int) -> list[dict]:
	"""A blocked unblock fix-up goes to the operator once, never to another fix-up (Q56)."""
	if ctx["kind"] != "issue" or origin < 1:
		raise UsageError("fixup-escalate needs a fix-up issue and its original item")
	item = ctx["item"]
	return [
		{
			"op": "operator_step",
			"key": f"unblock-fixup-{item}",
			"source": f"Unblock judge, fix-up #{item}",
			"steps": [
				{
					"title": f"Unblock fix-up #{item} is blocked ({ctx['stop']})",
					"instructions": (
						f"#{item} is the unblock judge's fix-up for #{origin}, and it is blocked itself. The judge never files"
						f" a fix-up for a fix-up. Clear the block on #{item}, or close #{item} and decide #{origin} directly."
					),
				}
			],
		},
		{
			"op": "comment",
			"issue": item,
			"body": "\n".join([
				f"This is the unblock judge's fix-up for #{origin}, and it is blocked ({ctx['stop']}). The judge does not file"
				" another fix-up for it; it is listed in the `ai:operator-step` issue instead.",
				"",
				f"<!-- ai:unblock-fixup-escalated:v1 item={item} -->",
			]),
		},
		{"op": "telegram", "level": "WARNING", "text": f"Unblock fix-up #{item} (for #{origin}) is blocked ({ctx['stop']}); listed under Operator steps"},
	]


def build_parser() -> argparse.ArgumentParser:
	parser = _Parser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
	plan_cmd = sub.add_parser("plan")
	plan_cmd.add_argument("--verdict-file", required=True)
	plan_cmd.add_argument("--context-file", required=True)
	followup_cmd = sub.add_parser("followup")
	followup_cmd.add_argument("--context-file", required=True)
	followup_cmd.add_argument("--fixup", required=True, type=int)
	# How the fix-up wait ended (#8191), used in the resume note.
	followup_cmd.add_argument("--done-text", default="merged")
	# Phase 5a (#10658): the merged fix-up's `_UNSET_OPERATOR_STEP` placeholder.
	followup_cmd.add_argument("--operator-step", default="")
	hold_followup_cmd = sub.add_parser("hold-followup")
	hold_followup_cmd.add_argument("--context-file", required=True)
	hold_followup_cmd.add_argument("--kind", required=True)
	hold_followup_cmd.add_argument("--ref", required=True)
	# Phase 5a (#10658): the hold's fix-up merged; resume with the code off.
	hold_followup_cmd.add_argument("--resumed-dark", action="store_true")
	followup_handoff_cmd = sub.add_parser("followup-handoff")
	followup_handoff_cmd.add_argument("--context-file", required=True)
	followup_handoff_cmd.add_argument("--fixup", required=True, type=int)
	followup_handoff_cmd.add_argument("--verdict", required=True)
	# How the fix-up wait ended (#8191): "merged", or "closed as already
	# implemented" for an implement success-no-op close.
	followup_handoff_cmd.add_argument("--done-text", default="merged")
	# Issue #11273: the integration lifetime-cap route (no model call).
	cap_route_cmd = sub.add_parser("integration-cap-route")
	cap_route_cmd.add_argument("--context-file", required=True)
	cap_route_cmd.add_argument("--state-file", required=True)
	cap_route_cmd.add_argument("--pr-facts-file", required=True)
	cap_route_cmd.add_argument("--decision-file", required=True)
	# Issue #11513: re-arm the resolver under a pr_mergeable hold (no model call).
	# Issue #11787: hand a green own-PR hold back to the merge path (no model call).
	handback_cmd = sub.add_parser("own-pr-hold-handback")
	handback_cmd.add_argument("--context-file", required=True)
	handback_cmd.add_argument("--kind", required=True)
	handback_cmd.add_argument("--ref", required=True)
	handback_cmd.add_argument("--pr-facts-file", required=True)
	rearm_cmd = sub.add_parser("integration-rearm-decide")
	rearm_cmd.add_argument("--state-file", required=True)
	rearm_cmd.add_argument("--pr-facts-file", required=True)
	rearm_cmd.add_argument("--hold-body-file", required=True)
	rearm_cmd.add_argument("--per-head", default=str(INTEGRATION_REARM_PER_HEAD_DEFAULT))
	# #10383: the fix-up head route and the verdict the judge records.
	route_cmd = sub.add_parser("fixup-route")
	route_cmd.add_argument("--verdict-file", required=True)
	route_cmd.add_argument("--context-file", required=True)
	owner_cmd = sub.add_parser("ci-owner")
	owner_cmd.add_argument("--item-file", required=True)
	owner_cmd.add_argument("--repo", required=True)
	# #10877: fix-up routing ignores markers quoted inside fenced code blocks.
	owner_cmd.add_argument("--outside-fences", action="store_true")
	# #9809: the issue's open implementation PR, from one fetched GraphQL response.
	impl_pr_cmd = sub.add_parser("impl-pr")
	impl_pr_cmd.add_argument("--graphql-file", required=True)
	impl_pr_cmd.add_argument("--item", required=True, type=int)
	impl_pr_cmd.add_argument("--repo", required=True)
	impl_pr_cmd.add_argument("--pipeline-login", required=True)
	# #10241: the issue's own open PRs and the reissue guard.
	own_prs_cmd = sub.add_parser("own-prs")
	own_prs_cmd.add_argument("--graphql-file", required=True)
	own_prs_cmd.add_argument("--item", required=True, type=int)
	own_prs_cmd.add_argument("--repo", required=True)
	own_prs_cmd.add_argument("--pipeline-login", required=True)
	# #11958: a re-issued or closed PR's own issue, from the same query.
	source_issue_cmd = sub.add_parser("source-issue")
	source_issue_cmd.add_argument("--graphql-file", required=True)
	source_issue_cmd.add_argument("--pr", required=True, type=int)
	source_issue_cmd.add_argument("--issue", required=True, type=int)
	source_issue_cmd.add_argument("--repo", required=True)
	# #10881: the issue's cross-referenced PRs with merge facts, from the same response.
	cross_ref_cmd = sub.add_parser("cross-ref-prs")
	cross_ref_cmd.add_argument("--graphql-file", required=True)
	cross_ref_cmd.add_argument("--item", required=True, type=int)
	cross_ref_cmd.add_argument("--repo", required=True)
	cross_ref_cmd.add_argument("--pipeline-login", required=True)
	own_guard_cmd = sub.add_parser("own-pr-guard")
	own_guard_cmd.add_argument("--context-file", required=True)
	own_guard_cmd.add_argument("--require-facts", action="store_true")
	# #8530: read-only checks of the fix-up-delivered close.
	delivered_cmd = sub.add_parser("fixup-delivered-body")
	delivered_cmd.add_argument("--item-file", required=True)
	delivered_cmd.add_argument("--repo", required=True)
	delivered_cmd.add_argument("--pipeline-login", required=True)
	regrant_cmd = sub.add_parser("regrant")
	regrant_cmd.add_argument("--context-file", required=True)
	regrant_cmd.add_argument("--rejection-file", required=True)
	# Issue #11082: the open fix-ups a verified `cancelled` closes.
	cancel_fixups_cmd = sub.add_parser("cancel-fixups")
	cancel_fixups_cmd.add_argument("--issues-file", required=True)
	cancel_fixups_cmd.add_argument("--item", required=True, type=int)
	cancel_fixups_cmd.add_argument("--trusted-login", required=True)
	escalate_cmd = sub.add_parser("fixup-escalate")
	escalate_cmd.add_argument("--context-file", required=True)
	escalate_cmd.add_argument("--origin", required=True, type=int)
	return parser


def run(argv: list[str] | None = None) -> dict:
	args = build_parser().parse_args(argv)
	if args.command == "ci-owner":
		item = _read_json(args.item_file, "--item-file")
		if not isinstance(item, dict):
			raise UsageError("--item-file must hold a JSON object")
		labels = [label.get("name") for label in item.get("labels") or [] if isinstance(label, dict) and isinstance(label.get("name"), str)]
		body = item.get("body") if isinstance(item.get("body"), str) else ""
		if args.outside_fences:
			body = _ci_owner_body_outside_fences(body)
		result = ci_owner_candidate(body, labels, args.repo)
		result["declared_branch"] = declared_integration_branch(body)
		return result
	if args.command == "impl-pr":
		try:
			raw = _read_json(args.graphql_file, "--graphql-file")
		except InputError:
			return implementation_pr_candidate(None, args.item, args.repo, args.pipeline_login)
		return implementation_pr_candidate(raw, args.item, args.repo, args.pipeline_login)
	if args.command == "own-prs":
		try:
			raw = _read_json(args.graphql_file, "--graphql-file")
		except InputError:
			return {"status": "unknown", "prs": []}
		return own_prs_from_graphql(raw, args.item, args.repo, args.pipeline_login)
	if args.command == "source-issue":
		try:
			raw = _read_json(args.graphql_file, "--graphql-file")
		except InputError:
			return {"status": "unknown", "reason": "unreadable"}
		return source_issue_facts(raw, args.pr, args.issue, args.repo)
	if args.command == "cross-ref-prs":
		try:
			raw = _read_json(args.graphql_file, "--graphql-file")
		except InputError:
			return {"status": "unreadable", "prs": []}
		return cross_referenced_prs(raw, args.item, args.repo, args.pipeline_login)
	if args.command == "cancel-fixups":
		if args.item < 1:
			raise UsageError("--item must be an issue number")
		return {"fixups": cancel_fixups(_read_json(args.issues_file, "--issues-file"), args.item, args.trusted_login)}
	if args.command == "fixup-delivered-body":
		return fixup_delivered_body(_read_json(args.item_file, "--item-file"), args.repo, args.pipeline_login)
	if args.command == "integration-rearm-decide":
		try:
			rearm_state = _read_json(args.state_file, "--state-file")
		except InputError:
			rearm_state = {}
		try:
			rearm_facts = _read_json(args.pr_facts_file, "--pr-facts-file")
		except InputError:
			rearm_facts = {}
		try:
			rearm_body = Path(args.hold_body_file).read_text(encoding="utf-8")
		except (OSError, UnicodeDecodeError):
			rearm_body = ""
		return integration_rearm_decide(rearm_state, rearm_facts, rearm_body, args.per_head)
	ctx = _context(_read_json(args.context_file, "--context-file"))
	if args.command == "followup":
		if args.fixup < 1:
			raise UsageError("--fixup must be an issue number")
		if args.done_text not in FIXUP_DONE_TEXTS:
			raise UsageError(f"--done-text must be one of {list(FIXUP_DONE_TEXTS)}")
		resume = reset_ops(ctx, f"fix-up #{args.fixup} {args.done_text}")
		if args.operator_step:
			return {"ops": operator_step_dark_ops(ctx, args.operator_step) + resume}
		return {"ops": resume}
	if args.command == "hold-followup":
		if args.resumed_dark:
			if args.kind != "placeholder_retired":
				raise UsageError("--resumed-dark is only for --kind placeholder_retired")
			dark = operator_step_dark_ops(ctx, args.ref)
			return {"ops": dark + reset_ops(ctx, f"operator step `{args.ref}` recorded; this item continues with that code off")}
		return {"ops": reset_ops(ctx, f"waited for {hold_description(args.kind, args.ref)}")}
	if args.command == "own-pr-hold-handback":
		try:
			handback_facts = _read_json(args.pr_facts_file, "--pr-facts-file")
		except InputError:
			handback_facts = {}
		return own_pr_hold_handback(ctx, args.kind, args.ref, handback_facts)
	if args.command == "followup-handoff":
		return {"ops": followup_handoff_ops(ctx, args.fixup, args.verdict, args.done_text)}
	if args.command == "regrant":
		rejection = _read_json(args.rejection_file, "--rejection-file")
		if not isinstance(rejection, dict) or rejection.get("status") != "ok":
			raise UsageError("--rejection-file must hold an ok automation-path rejection")
		return {"ops": regrant_ops(ctx, rejection.get("run", ""), rejection.get("paths") or [])}
	if args.command == "fixup-escalate":
		return {"ops": fixup_escalate_ops(ctx, args.origin)}
	if args.command == "integration-cap-route":
		cap_state = _read_json(args.state_file, "--state-file")
		try:
			cap_facts = _read_json(args.pr_facts_file, "--pr-facts-file")
		except InputError:
			cap_facts = {}
		return integration_cap_route(ctx, cap_state, cap_facts, _read_json(args.decision_file, "--decision-file"))
	if args.command == "fixup-route":
		route_verdict = _read_json(args.verdict_file, "--verdict-file")
		if not isinstance(route_verdict, dict):
			raise UsageError("--verdict-file must hold a JSON object")
		return fixup_route_result(route_verdict, ctx)
	if args.command == "own-pr-guard":
		if not _reissue_own_pr_guard_enabled():
			return {"outcome": "disabled", "reason": "", "pr": None, "body": ""}
		if args.require_facts and ctx["kind"] == "issue" and not ctx["tracking"] and ctx.get("own_prs") is None:
			ctx = dict(ctx, own_prs={"status": "unknown", "prs": []})
		refusal = own_pr_guard(ctx)
		if refusal is None:
			return {"outcome": "proceed", "reason": "", "pr": None, "body": ""}
		return {"outcome": "refused", **refusal}
	verdict = _read_json(args.verdict_file, "--verdict-file")
	if not isinstance(verdict, dict):
		raise UsageError("--verdict-file must hold a JSON object")
	return {"ops": plan(verdict, ctx)}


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
