<!-- agents: section="Workflow architecture" -->
Host-only re-issue follow-ups (#12568): before building the re-issue context,
`_resolver_reissue_read_followups` (`scripts/review_conflict_resolve.sh`, trusted
PR only) lists open issues by the pipeline login
(`REVIEW_GITHUB_AI_GRANT_PIPELINE_LOGIN`, else one `gh api user`) with one
paginated `creator=` listing (at most 2000 records; §14 audit: no existing read
has them) and keeps those with an exact
`<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<n> route=pr_branch blocking=<b> -->` or
`<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->` line (at most 10; further
matches go to `review_followups_omitted`, named only). For each kept follow-up
with comments it reads them once (later review rounds comment on the
follow-up) and keeps the pipeline login's comments that open with the review
loop's first line and carry the FOLLOWUP marker line (`review_comments`); an
unread list sets `review_comments_complete=false`, so that follow-up is quoted
but never marked or retired. They reach
`unblock_actions.py` as `review_followups` / `review_followups_login`, validated
again in `_context`; the body gains
`## Open review findings of the closed pull request` before the spec (findings
quoted and neutralised like the spec, marker / branch / routing lines dropped,
paths labelled inside or outside the original `files_touched` grant, no block
written; 30,000 characters, a finding that does not fit is named with its
link). A follow-up whose findings were all quoted gets
`<!-- ai:reissue-followup:v1 pr=<p> issue=<n> -->`; only those, read from the
create op this run planned, are retired by `_resolver_reissue_retire_followups`
after the PR close: one open-pulls listing on the closed PR's head branch, then
per follow-up a note (`Refs #<replacement>`) and close on its bound PR (pipeline
login, same repository, head `ai/issue-<n>`) and on the follow-up itself (not
planned). A failed login, listing or write is a `::warning::` and the re-issue
goes ahead as before; a failed create or PR close retires nothing.
`CONFLICT_RESOLVER_HOST_ONLY_REISSUE ... outcome=reissued` ends with
`followups=<carried count>`.
