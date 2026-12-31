<!-- agents: section="Workflow architecture" -->
Plan autopilot finished projects (#12665): `classify_open_projects`
(`scripts/plan_autopilot.py`) gives `verdict=finished reason=project_complete`
on the existing `PLAN_AUTOPILOT_PROJECT_WAIT` line to an open tracking issue
that carries `ai:validated`, has no open `ai:orchestrator-managed` sub-issue,
has a known non-default integration branch with no open pull request into it,
and has a comment by the pipeline login (`GET user`) whose first line is the
`## ✅ Final merge complete` heading `post_tracking_comment` writes after the
final squash merge (`FINAL_MERGE_COMMENT_RE`). A finished project neither
blocks nor counts toward `MAX_OPEN_PROJECTS`; its plans stay in `in_flight`,
in collect's `open_tracking` and under the dispatch `recommended_plan_in_flight`
refusal, so it is never started twice. A candidate that misses a condition
keeps `reason=no_open_subissue` (existing verdicts and reasons keep their
names); a failed or truncated read gives `read_failed` (marker unsaved,
dispatch re-check raises). A final-merge comment by another account
(including OWNER, or an unsigned or unverified `github-actions[bot]` post) does
not count; a signed job-token post (`scripts/comment_signature.py`) counts as
its signing login only when `AI_COMMENT_SIGNING_SECRET` is in the step's
environment and the signature verifies for that tracking issue
(`_verified_comment`). More than `MAX_WAIT_COMMENT_READS` candidates read no
comments and block.
Read cost: the comments of a project are read only when it has no open
sub-issue and carries `ai:validated` (one listing each); the tracking
re-listing, pulls listing and `GET user` are read at most once per check and
shared with the waiting-project stages; at the cap with no `ai:validated`
project nothing is read. `_tracking_from_file` keeps `labels` from
`tracking_issues.json`, so the poll step's pre-filter costs no call. The gate
result gains `finished_projects` (`[{number, title, plans}]`, set even on a
`project_open` skip); the dispatch re-check allows waiting or finished
projects and re-runs the same rule. The status issue lists them under
`## Finished projects still open` (audited report) or as
`**Finished project #<n> ...**` lines (skip report). Tests:
`tests/test_plan_autopilot.py::test_finished_project_does_not_block_or_count`,
`test_finished_project_each_missing_condition_blocks`,
`test_finished_project_plan_is_not_started_again`,
`test_dispatch_recheck_follows_finished_rule`,
`test_status_issue_lists_finished_projects`,
`test_projects_subcommand_counts_finished_project_from_tracking_file`.
