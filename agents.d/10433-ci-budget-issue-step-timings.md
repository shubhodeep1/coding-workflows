<!-- agents: section="Workflow file size limit" -->
- Planning figures in job-duration issues (#10433): `scripts/ci_budget_watch.py`
  stores the slow job's `SLOWEST_STEPS_ROWS` (5) slowest steps and the headroom of
  up to `HEADROOM_ROWS` (12) other jobs of the same run on each `job_duration`
  finding (`_attach_planning_figures`), and `issue_body` appends them as markdown
  tables after the existing paragraphs. Durations are measured like the check
  (first started step to `completed_at`; skipped jobs, jobs that ran no step,
  jobs with unusable times and jobs without `timeout-minutes` are left out;
  matrix legs use the base job's timeout). The headroom table lists jobs whose
  conclusion is `success` first; any other job is labelled `(conclusion: <c>)`
  and listed after them with a note, because a failed or cancelled leg may have
  stopped early and show false headroom, while one cancelled at its timeout
  shows no room. The 12-row cap keeps up to `NON_GREEN_HEADROOM_ROWS` (4) of
  those rows (least headroom first) even when 12 or more jobs finished green,
  and the note names the green-first order only when a green row is listed.
  Gate findings get the figures only when the gate
  jobs list carries `steps`; otherwise the gate issue text is unchanged. Cells go through `_md_table_cell`
  (line breaks, `|`, backticks, brackets, `&<>` and `@` escaped; 120-char cap).
  No extra API read; any error prints a `::notice::` and leaves the issue text
  as before. Marker and title are unchanged.
